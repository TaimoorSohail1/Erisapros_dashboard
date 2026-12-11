"""Durable manual send intents; contention never becomes a vendor failure."""
import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta
import hashlib
import json
import logging
import re
from uuid import uuid4
from fastapi import HTTPException
from app.models import FTWilliamsSendUpdateRequest, FTWilliamsReview
from app.services.atomic_records import AtomicRecords

logger = logging.getLogger(__name__)
active_send_operation = ContextVar('active_send_operation', default=None)
TERMINAL = {'SUCCEEDED', 'FAILED', 'STALE'}


class FTWPlanBusy(ValueError):
    pass


async def renew_plan_lease(repo, key, owner, seconds, task):
    """Do not allow a long verification to outlive its exclusive plan writer."""
    while True:
        await asyncio.sleep(max(1,min(15,seconds/3)))
        try:
            renewed = await repo.renew_ftw_plan_lease(key,owner,seconds)
        except Exception:
            renewed = False
        if not renewed:
            task.cancel('send-operation-lease-lost')
            return


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


class FTWSendOperations:
    def __init__(self, repo, review_service=None):
        self.repo = repo
        self.jobs = AtomicRecords(repo, 'ftw_send_operations')
        self.review_service = review_service

    async def _context(self, filing_id, payload):
        from app.services.ftwilliams_review import FTWilliamsReviewService
        filing,review,source_fields = await asyncio.gather(self.repo.get_filing(filing_id),
            self.repo.get_ftwilliams_review(filing_id),self.repo.list_fields(filing_id))
        if not filing or filing.status in {'DELETED', 'SUPERSEDED'}:
            raise HTTPException(404, 'Filing not found')
        if filing.schedule_a_group_ids or filing.schedule_a_grouping_state:
            raise HTTPException(409, 'Choose an individual Schedule A before sending.')
        if filing.import_reprocessing_job_id:
            raise HTTPException(409, 'The source is being refreshed. Retry after processing finishes.')
        if not review:
            raise HTTPException(409, 'Refresh FT Williams data before sending.')
        fields = {f.id:f for f in source_fields}
        selected = payload.selected_field_ids or []
        if any(fid not in fields for fid in selected):
            raise HTTPException(409, 'A selected field no longer exists. Refresh before sending.')
        return {
            'source':FTWilliamsReviewService.source_context_sha256(filing),
            'target':[review.ftw_customer_id,review.ftw_plan_id,review.year,review.ftw_seq_no],
            'fields':{fid:[fields[fid].proposed_value,fields[fid].decision_revision,fields[fid].keep_current_context]
                      for fid in selected},
            'brokers':_hash([r.model_dump(mode='json') for r in filing.schedule_a_broker_rows])
                      if payload.include_broker_updates else None,
        }

    async def submit(self, filing_id, payload, actor=None):
        request_id = payload.request_id or str(uuid4())
        key = _hash([filing_id,request_id])
        body = payload.model_dump(exclude={'request_id'})
        previous = await self.jobs.get(key)
        if previous:
            if previous['payload'] != body:
                raise HTTPException(409, 'Request ID was already used for another send.')
            return self.ack(previous)
        context = await self._context(filing_id, payload)
        now = datetime.utcnow()
        job = await self.jobs.insert(key, {'filing_id':filing_id,'payload':body,'context':context,
            'actor':actor or {},'state':'QUEUED','owner':None,'lease_until':None,'retry_at':None,
            'created_at':now,'updated_at':now,'attempt':None,'dispatched_operations':[], 'error':None})
        if job['payload'] != body:
            raise HTTPException(409, 'Request ID was already used for another send.')
        await self.repo.update_active_filing(filing_id, {'ftw_send_operation_id':key,'ftw_send_operation_state':job['state']})
        return self.ack(job)

    @staticmethod
    def ack(job):
        return {'operation_id':job['_id'],'state':job['state'],'error':job.get('error')}

    async def status(self, filing_id, operation_id):
        job = await self.jobs.get(operation_id)
        if not job or job['filing_id'] != filing_id:
            raise HTTPException(404, 'Send operation not found')
        result = self.ack(job)
        result['ftw_review'] = await self.repo.get_ftwilliams_review(filing_id) if job['state'] in TERMINAL else None
        return result

    async def _admission(self, job):
        from app.services.field_decisions import FieldDecisionService
        if await FieldDecisionService(self.repo).pending(job['filing_id']):
            raise FTWPlanBusy('A field choice is still being verified.')
        current = await self._context(job['filing_id'], FTWilliamsSendUpdateRequest(**job['payload']))
        if current != job['context']:
            raise HTTPException(409, 'The source, choices or destination changed while this send was queued.')

    async def _record_dispatch(self, job, owner, review, operation):
        await self._admission(job)
        latest = await self.jobs.get(job['_id'])
        if not latest or latest.get('owner') != owner:
            raise ValueError('The send worker no longer owns this operation.')
        attempt = review.model_dump(mode='json',include={
            'filing_id','ftw_customer_id','ftw_plan_id','customer_id','plan_id','year','comparison_year',
            'ftw_seq_no','schedule_a_match','schedule_a_records','update_xml_5500','update_xml_schedule_a'})
        for attr in ('update_xml_5500','update_xml_schedule_a'):
            if attempt.get(attr):
                attempt[attr]=re.sub(r'(<KeyID>).*?(</KeyID>)',r'\1***\2',attempt[attr],flags=re.S)
        operations = list(dict.fromkeys([*latest.get('dispatched_operations',[]), operation]))
        for op, attr in [('update_5500','update_xml_5500'),('update_schedule_a','update_xml_schedule_a')]:
            if op not in operations:
                attempt[attr] = None
        saved = await self.jobs.update(job['_id'], {'attempt':attempt,'dispatched_operations':operations,
            'updated_at':datetime.utcnow()}, where={'owner':owner})
        if not saved:
            raise ValueError('The dispatch intent could not be saved.')

    async def process_once(self, *, ignore_backoff=False):
        now = datetime.utcnow()
        eligibility={'state':{'$in':['QUEUED','RUNNING','VERIFYING','UNKNOWN']},'$and':[
            {'$or':[{'owner':None},{'lease_until':None},{'lease_until':{'$lte':now}}]},
            {'$or':[{'retry_at':None},{'retry_at':{'$lte':now}}]}]}
        if ignore_backoff:
            eligibility['$and'].pop()
        jobs = await self.jobs.find(eligibility, 100)
        for job in jobs:
            if not ignore_backoff and job.get('retry_at') and job['retry_at'] > now:
                continue
            if job.get('owner') and job.get('lease_until') and job['lease_until'] > now:
                continue
            owner = str(uuid4())
            recovering = job['state'] in {'RUNNING','VERIFYING','UNKNOWN'} and bool(job.get('attempt'))
            claimed = await self.jobs.update(job['_id'], {'state':'VERIFYING' if recovering else 'RUNNING',
                'owner':owner,'lease_until':now+timedelta(seconds=90),'updated_at':now},
                where={'state':job['state'],'owner':job.get('owner'),'lease_until':job.get('lease_until')})
            if not claimed:
                continue
            job = claimed
            task = asyncio.current_task()
            heartbeat = asyncio.create_task(self._heartbeat(job['_id'], owner, task))
            from app.services.ftwilliams_review import FTWilliamsReviewService
            service = self.review_service or FTWilliamsReviewService()
            token = active_send_operation.set(lambda review, op: self._record_dispatch(job,owner,review,op))
            try:
                if recovering:
                    # Never replay an uncertain write. The captured selected
                    # XML, not a later full-review preview, owns this readback.
                    attempt = FTWilliamsReview.model_validate(job['attempt'])
                    verified = await service._verify_update_readback(attempt)
                    if not verified['success']:
                        await self._finish(job, owner, 'UNKNOWN', 'Awaiting confirmation of the previous update.', retry=30)
                        return True
                    await self._admission(job)
                    # A fresh guarded send reconciles already-applied values
                    # as no-ops and can finish an undispatched second document.
                else:
                    await self._admission(job)
                result = await service.send_approved_update(job['filing_id'],
                    FTWilliamsSendUpdateRequest(**job['payload']), admission_check=lambda: self._admission(job))
                if result and result.update_verification_success:
                    await self._finish(job, owner, 'SUCCEEDED', None)
                elif result and result.status == 'UPDATE_UNKNOWN':
                    await self._finish(job, owner, 'UNKNOWN', 'Awaiting FT Williams verification.', retry=30)
                else:
                    await self._finish(job, owner, 'FAILED', (result.error_message if result else None)
                        or 'The selected update could not be verified.')
                return True
            except FTWPlanBusy:
                await self._finish(job, owner, 'QUEUED', None, retry=2)
                return True
            except HTTPException as exc:
                await self._finish(job, owner, 'STALE', str(exc.detail))
                return True
            except asyncio.CancelledError:
                # Keep the durable intent and lease. A replacement worker will
                # verify dispatched XML after expiry instead of resending it.
                raise
            except Exception as exc:
                latest = await self.jobs.get(job['_id'])
                dispatched = bool(latest and latest.get('attempt'))
                await self._finish(job, owner, 'UNKNOWN' if dispatched else 'FAILED',
                    'The result is being checked.' if dispatched else str(exc)[:400], retry=30 if dispatched else None)
                return True
            finally:
                active_send_operation.reset(token)
                heartbeat.cancel()
                try:
                    await heartbeat
                except (asyncio.CancelledError, Exception):
                    pass
        return False

    async def _finish(self, job, owner, state, error, retry=None):
        saved = await self.jobs.update(job['_id'], {'state':state,'error':error,'owner':None,'lease_until':None,
            'retry_at':datetime.utcnow()+timedelta(seconds=retry) if retry else None,
            'updated_at':datetime.utcnow()}, where={'owner':owner})
        if saved:
            if hasattr(self.repo,'db'):
                from bson import ObjectId
                await self.repo.db.filings.update_one({'_id':ObjectId(job['filing_id']),
                    'ftw_send_operation_id':job['_id'],'status':{'$nin':['DELETED','SUPERSEDED']}},
                    {'$set':{'ftw_send_operation_state':state}})
            else:
                filing = await self.repo.get_filing(job['filing_id'])
                if filing and filing.ftw_send_operation_id == job['_id']:
                    await self.repo.update_active_filing(job['filing_id'], {'ftw_send_operation_state':state})

    async def _heartbeat(self, operation_id, owner, task):
        while True:
            await asyncio.sleep(15)
            try:
                saved = await self.jobs.update(operation_id, {'lease_until':datetime.utcnow()+timedelta(seconds=90)},
                    where={'owner':owner})
                if not saved:
                    task.cancel('send-operation-lease-lost')
                    return
            except Exception:
                task.cancel('send-operation-lease-lost')
                return


async def run_ftw_send_worker():
    from app.repositories import get_repository
    async def lane():
        while True:
            try:
                if await FTWSendOperations(get_repository()).process_once():
                    continue
                from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
                if await SharedWorksheetDecisions(get_repository()).process_refresh_once():
                    continue
            except asyncio.CancelledError as exc:
                if exc.args and exc.args[0] == 'send-operation-lease-lost':
                    asyncio.current_task().uncancel()
                else:
                    raise
            except Exception:
                logger.exception('Durable FT Williams send worker will retry.')
            await asyncio.sleep(1)
    workers = [asyncio.create_task(lane()) for _ in range(4)]
    try:
        await asyncio.gather(*workers)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
