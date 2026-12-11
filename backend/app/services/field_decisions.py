"""Durable decision commands: acknowledge intent first, verify and apply separately."""
import asyncio,hashlib,json,logging
from datetime import datetime,timedelta
from types import SimpleNamespace
from uuid import uuid4
from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import PyMongoError
from app.models import ExtractedField,FieldEditRequest
from app.services.atomic_records import AtomicRecords

logger=logging.getLogger(__name__)
PENDING={'RESERVING','QUEUED','VERIFYING'}
HEARTBEAT_SECONDS=15

def _hash(value):return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

def field_binding(field):
    return _hash(field.model_dump(include={'id','filing_id','value','proposed_value','mapped_rule_key','form_type','status','updated_at','keep_current_context'}))

class FieldDecisionService:
    def __init__(self,repo):
        self.repo=repo;self.jobs=AtomicRecords(repo,'field_decision_jobs');self.leases=AtomicRecords(repo,'field_decision_leases')

    async def field(self,filing_id,field_id):
        if hasattr(self.repo,'db'):
            from app.repositories import from_mongo
            from pymongo.read_preferences import ReadPreference
            if not ObjectId.is_valid(field_id):return None
            doc=await self.repo.db.get_collection('extracted_fields',read_preference=ReadPreference.PRIMARY).find_one({'_id':ObjectId(field_id),'filing_id':filing_id})
            return from_mongo(doc,ExtractedField) if doc else None
        f=self.repo.fields.get(field_id)
        return f.model_copy(deep=True) if f and f.filing_id==filing_id else None

    async def _reserve(self,job,field=None):
        # The revision/updated-at CAS below revalidates this snapshot. Reusing
        # the admission read avoids another network round trip before the ack.
        f=field if field is not None else await self.field(job['filing_id'],job['field_id'])
        if not f:return False
        if f.pending_decision_id==job['_id']:return True
        if f.pending_decision_id or f.decision_revision!=job['expected_revision'] or field_binding(f)!=job['field_binding']:return False
        updates={'decision_revision':job['expected_revision']+1,'pending_decision_id':job['_id']}
        if hasattr(self.repo,'db'):
            q={'_id':ObjectId(f.id),'filing_id':f.filing_id,'pending_decision_id':None,'$or':[{'decision_revision':job['expected_revision']}]}
            if job['expected_revision']==0:q['$or'].append({'decision_revision':{'$exists':False}})
            q['updated_at']={'$in':[f.updated_at,f.model_dump(mode='json')['updated_at']]}
            result=await self.repo.db.extracted_fields.update_one(q,{'$set':updates})
            if result.matched_count==1:return True
            current=await self.field(job['filing_id'],job['field_id'])
            return bool(current and current.pending_decision_id==job['_id'] and current.decision_revision==job['expected_revision']+1)
        async with self.jobs.lock:
            current=self.repo.fields.get(f.id)
            if current and current.pending_decision_id==job['_id']:return True
            if not current or current.pending_decision_id or current.decision_revision!=job['expected_revision'] or field_binding(current)!=job['field_binding']:return False
            self.repo.fields[f.id]=current.model_copy(update=updates);return True

    async def _clear_pending(self,job):
        if hasattr(self.repo,'db'):
            await self.repo.db.extracted_fields.update_one({'_id':ObjectId(job['field_id']),'filing_id':job['filing_id'],'pending_decision_id':job['_id']},{'$set':{'pending_decision_id':None}})
        else:
            async with self.jobs.lock:
                f=self.repo.fields.get(job['field_id'])
                if f and f.pending_decision_id==job['_id']:self.repo.fields[f.id]=f.model_copy(update={'pending_decision_id':None})

    async def _submission_context(self,filing_id,field_id):
        if not hasattr(self.repo,'db'):
            return await asyncio.gather(self.repo.get_filing(filing_id),self.field(filing_id,field_id),
                                        self.repo.get_ftwilliams_review(filing_id))
        if not ObjectId.is_valid(filing_id) or not ObjectId.is_valid(field_id):return None,None,None
        from app.models import Filing
        from app.repositories import from_mongo
        from pymongo.read_preferences import ReadPreference
        # Admission needs source/revision/target bindings, not the large XML,
        # broker and comparison snapshots used later by the verification worker.
        collection=lambda name:self.repo.db.get_collection(name,read_preference=ReadPreference.PRIMARY)
        filing,field,review=await asyncio.gather(
            collection('filings').find_one({'_id':ObjectId(filing_id)}, {k:1 for k in (
                'file_name','content_type','file_size','status','s3_key','package_documents','field_rule_set_version',
                'import_reprocessing_job_id','schedule_a_grouping_state','schedule_a_parent_filing_id','schedule_a_source_group')}),
            collection('extracted_fields').find_one({'_id':ObjectId(field_id),'filing_id':filing_id},{k:1 for k in (
                'filing_id','source_field_name','normalized_field_name','form_type','value','proposed_value','mapped_rule_key',
                'status','updated_at','keep_current_context','decision_revision','pending_decision_id')}),
            collection('ftwilliams_reviews').find_one({'filing_id':filing_id},{k:1 for k in (
                'ftw_customer_id','ftw_plan_id','year','ftw_seq_no')}))
        return (from_mongo(filing,Filing) if filing else None,
                from_mongo(field,ExtractedField) if field else None,
                SimpleNamespace(**{k:review.get(k) for k in ('ftw_customer_id','ftw_plan_id','year','ftw_seq_no')}) if review else None)

    async def submit(self,filing_id,field_id,payload,actor=None):
        if not payload.request_id:raise HTTPException(422,'An asynchronous decision requires a request ID.')
        key=_hash([filing_id,payload.request_id]);body=payload.model_dump(exclude={'request_id'})
        previous=await self.jobs.get(key)
        if previous:
            if previous['field_id']!=field_id or previous['payload']!=body:raise HTTPException(409,'Request ID was already used for a different decision.')
            return self.ack(previous)
        filing,f,review=await self._submission_context(filing_id,field_id)
        if not filing or filing.status in {'DELETED','SUPERSEDED'} or not f:raise HTTPException(404,'Filing or field not found.')
        if filing.import_reprocessing_job_id:raise HTTPException(409,'This filing is being refreshed. Retry the choice after processing finishes.')
        if filing.schedule_a_grouping_state:raise HTTPException(409,'Choose an individual Schedule A before editing.')
        if filing.schedule_a_parent_filing_id:
            from app.services.schedule_a_group_workflow import assert_group_current
            try:await assert_group_current(filing,self.repo)
            except ValueError as exc:raise HTTPException(409,str(exc)) from exc
        from app.services.ftwilliams_review import FTWilliamsReviewService
        target=self.target(review)
        if payload.decision=='KEEP_CURRENT' and not target:raise HTTPException(422,'Keep Current requires a current FT Williams target.')
        revision=f.decision_revision if payload.expected_revision is None else payload.expected_revision
        job=await self.jobs.insert(key,{'filing_id':filing_id,'field_id':field_id,'payload':body,'actor':actor or {},
            'state':'RESERVING','created_at':datetime.utcnow(),'updated_at':datetime.utcnow(),'expected_revision':revision,
            'field_binding':field_binding(f),'source_binding':FTWilliamsReviewService.source_context_sha256(filing),
            'field_snapshot':f.model_dump(mode='json',include={'value','proposed_value','status','updated_at'}),
            'target_binding':target,
            'lease_until':None,'owner':None,'automation_pending':False})
        if job['field_id']!=field_id or job['payload']!=body:raise HTTPException(409,'Request ID conflict.')
        if job['state']=='RESERVING':
            if not await self._reserve(job,field=f):
                failed=await self.jobs.update(key,{'state':'FAILED','error':'The field changed or another choice is pending. Refresh and retry.'},
                                              where={'state':'RESERVING','owner':None})
                if not failed:
                    latest=await self.jobs.get(key)
                    if latest and latest['state'] in {'QUEUED','VERIFYING','SAVED'}:
                        return self.ack(latest)
                raise HTTPException(409,'The field changed or another choice is pending. Refresh and retry.')
            job=await self.jobs.update(key,{'state':'QUEUED','updated_at':datetime.utcnow()},where={'state':'RESERVING'}) or await self.jobs.get(key)
        return self.ack(job)

    @staticmethod
    def ack(job):return {'operation_id':job['_id'],'field_id':job['field_id'],'state':job['state'],'revision':job['expected_revision']+1}

    @staticmethod
    def target(review):
        if not review:return None
        values=[review.ftw_customer_id,review.ftw_plan_id,review.year,review.ftw_seq_no]
        return values if all(values[:3]) else None

    async def status(self,filing_id,operation_id):
        job=await self.jobs.get(operation_id)
        if not job or job['filing_id']!=filing_id:raise HTTPException(404,'Decision operation not found.')
        result={**self.ack(job),'error':job.get('error')}
        if job['state']=='SAVED':
            result['field']=await self.field(filing_id,job['field_id'])
            review=await self.repo.get_ftwilliams_review(filing_id)
            result['comparison']=next((r for r in review.fields if r.field_id==job['field_id']),None) if review else None
            result['ftw_review']=review
            filing=await self.repo.get_filing(filing_id)
            result['proposed_xml']=filing.proposed_xml if filing else ''
        return result

    async def pending(self,filing_id):return bool(await self.jobs.find({'filing_id':filing_id,'state':{'$in':list(PENDING)}},1))

    async def process_once(self):
        now=datetime.utcnow()
        candidates=await self.jobs.find({'$and':[
            {'$or':[{'retry_at':None},{'retry_at':{'$lte':now}}]},
            {'$or':[{'state':{'$in':['RESERVING','QUEUED']}},{'state':'VERIFYING','lease_until':{'$lte':now}},{'state':'SAVED','automation_pending':True}]},
        ]},40)
        candidates.sort(key=lambda j:(j['state']=='SAVED',j['created_at']))
        for job in candidates:
            owner=str(uuid4());fid=job['filing_id']
            await self.leases.insert(fid,{'owner':None,'expires_at':now,'created_at':now})
            lease=await self.leases.update(fid,{'owner':owner,'expires_at':now+timedelta(seconds=90)},where={'expires_at':{'$lte':now}})
            if not lease:continue
            heartbeat=asyncio.create_task(self._heartbeat(fid,owner,job['_id'],asyncio.current_task()))
            try:
                job=await self.jobs.get(job['_id'])
                if job['state']=='SAVED':
                    from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
                    await SharedWorksheetDecisions(self.repo).publish(job.get('shared_decision_snapshot'),job['_id'])
                    await self._clear_pending(job)
                    if await self.pending(fid):continue
                    from app.api.filings import continue_ftw_automation
                    review=await self.repo.get_ftwilliams_review(fid)
                    await continue_ftw_automation(fid,review,propagate_failure=True)
                    await self.jobs.update(job['_id'],{'automation_pending':False,'updated_at':datetime.utcnow()})
                    return True
                if job['state']=='RESERVING':
                    if not await self._reserve(job):raise ValueError('The field changed before the queued choice could be reserved.')
                elif job['state'] not in {'QUEUED','VERIFYING'}:continue
                job=await self.jobs.update(job['_id'],{'state':'VERIFYING','owner':owner,'lease_until':datetime.utcnow()+timedelta(seconds=90),'retry_at':None,'updated_at':datetime.utcnow()})
                filing=await self.repo.get_filing(fid);field=await self.field(fid,job['field_id'])
                from app.services.ftwilliams_review import FTWilliamsReviewService
                if not filing or filing.status in {'DELETED','SUPERSEDED'}:raise ValueError('This filing is no longer active.')
                if FTWilliamsReviewService.source_context_sha256(filing)!=job['source_binding']:raise ValueError('The source packet changed. Refresh before deciding.')
                if not field or field.decision_revision!=job['expected_revision']+1 or field.pending_decision_id!=job['_id']:raise ValueError('The field changed. Refresh before deciding.')
                if field_binding(field)!=job['field_binding'] and field.applied_decision_id!=job['_id']:raise ValueError('The field changed. Refresh before deciding.')
                current_review=await self.repo.get_ftwilliams_review(fid)
                if job.get('target_binding') and self.target(current_review)!=job['target_binding']:raise ValueError('The FT Williams target changed. Refresh before deciding.')
                from app.api.filings import update_field
                from app.services.decision_context import active_decision
                request=SimpleNamespace(headers={},state=SimpleNamespace(user=job['actor'],defer_decision_automation=True))
                token=active_decision.set({'operation_id':job['_id'],'field_id':field.id,'revision':job['expected_revision']+1,
                    'field_snapshot':job['field_snapshot'],'field_binding':job['field_binding']})
                try:await update_field(fid,field.id,FieldEditRequest(**job['payload']),request)
                finally:active_decision.reset(token)
                saved=await self.jobs.update(job['_id'],{'state':'SAVED','automation_pending':True,
                    'shared_decision_snapshot':getattr(request.state,'shared_decision_snapshot',None),
                    'owner':None,'lease_until':None,'updated_at':datetime.utcnow()},where={'owner':owner})
                if not saved:return True
                await self._clear_pending(job)
                return True
            except asyncio.CancelledError as exc:
                if exc.args and exc.args[0]=='field-decision-lease-lost':
                    asyncio.current_task().uncancel()
                    return True
                raise
            except PyMongoError:
                # A write can succeed before its acknowledgement is lost. Keep
                # the same command/pending marker and resume from applied_decision_id.
                current=await self.jobs.get(job['_id'])
                if current and current['state']!='SAVED' and current.get('owner')!=owner:return True
                state='SAVED' if current and current['state']=='SAVED' else 'QUEUED'
                await self.jobs.update(job['_id'],{'state':state,'owner':None,'lease_until':None,
                    'retry_at':datetime.utcnow()+timedelta(seconds=2),'updated_at':datetime.utcnow()})
                logger.warning('Database acknowledgement interrupted a decision for filing %s; same command will resume.',fid)
                return True
            except Exception as exc:
                if job['state']=='SAVED':
                    # Saving and later automation have independent outcomes.
                    await self.jobs.update(job['_id'],{'automation_pending':True,
                        'retry_at':datetime.utcnow()+timedelta(seconds=30),'updated_at':datetime.utcnow()})
                    logger.warning('Automation after a saved decision will retry for filing %s.',fid)
                    return True
                # A stale/failed choice never appears saved and never authorizes a send.
                error=exc.detail if isinstance(exc,HTTPException) and isinstance(exc.detail,str) else str(exc) if isinstance(exc,ValueError) else 'The choice could not be verified. Refresh and try again.'
                expected_owner={'state':'RESERVING','owner':None} if job['state']=='RESERVING' else {'owner':owner}
                failed=await self.jobs.update(job['_id'],{'state':'FAILED','error':error[:400],'owner':None,'lease_until':None,'updated_at':datetime.utcnow()},where=expected_owner)
                if not failed:return True
                await self._clear_pending(job)
                logger.warning('Field decision failed for filing %s: %s',fid,type(exc).__name__)
                return True
            finally:
                heartbeat.cancel()
                try:await heartbeat
                except (asyncio.CancelledError,Exception):pass
                await self.leases.update(fid,{'expires_at':datetime.utcnow(),'owner':None},where={'owner':owner})
        return False

    async def _heartbeat(self,filing_id,owner,operation_id,processing_task):
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                lease=await self.leases.update(filing_id,{'expires_at':datetime.utcnow()+timedelta(seconds=90)},where={'owner':owner})
                if not lease:raise RuntimeError('Decision worker lost its filing lease.')
                await self.jobs.update(operation_id,{'lease_until':datetime.utcnow()+timedelta(seconds=90)},where={'owner':owner})
        except asyncio.CancelledError:raise
        except Exception:
            processing_task.cancel('field-decision-lease-lost');raise

async def run_field_decision_worker():
    from app.repositories import get_repository
    async def lane():
        while True:
            try:
                # Admission can be paused for rollback; already accepted work
                # must still drain before any compatible worker is removed.
                if await FieldDecisionService(get_repository()).process_once():continue
            except asyncio.CancelledError:raise
            except Exception:logger.exception('Durable field decision worker will retry.')
            await asyncio.sleep(.5)
    tasks=[asyncio.create_task(lane()) for _ in range(4)]
    try:await asyncio.gather(*tasks)
    finally:
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
