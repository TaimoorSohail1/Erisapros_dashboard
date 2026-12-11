"""Reuse verified plan choices only for the same scoped value conflict."""
from datetime import datetime, timedelta
import asyncio
import hashlib
import json
from uuid import uuid4
from app.models import ExtractedFieldStatus
from app.models import DocumentType, NormalizedExtractionResult
from app.services.atomic_records import AtomicRecords
from app.services.automatic_update_policy import SCHEDULE_A_REFERENCE_RULE_MAP
from app.services.ftwilliams_tags import normalize_compare_value, resolve_ftw_current_value, resolve_ftw_tag, values_meaningfully_different

SHARED_RULES = frozenset('form_5500_part_i_'+suffix for suffix in (
    '1a_plan_name','1b_plan_number_pn','1d_plan_sponsor_name','1e_plan_sponsor_ein',
    '1f_plan_sponsor_address','1g_business_code','1h_plan_sponsor_phone_number'))
YEAR_RULES = ('form_5500_part_i_6_plan_year_beginning_date','form_5500_part_i_7_plan_year_ending_date')


def _year_context(fields, parent, schedule):
    by_key = {f.mapped_rule_key:f for f in fields}
    source = [str(by_key[k].proposed_value or by_key[k].value) if k in by_key else '' for k in YEAR_RULES]
    values = [*source, *[str(data.get(tag) or '') for data in (parent,schedule)
                        for tag in ('PlanYearBeginDate','PlanYearEndDate')]]
    return [normalize_compare_value(v) for v in values]


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _scope(filing, target):
    values = [target.get('ftw_customer_id'),target.get('ftw_plan_id'),target.get('year')]
    if not all(values):
        return None
    from app.repositories import dashboard_sharefile_company_identity
    derived = dashboard_sharefile_company_identity(filing.model_dump())
    client = filing.dashboard_client_group_key or derived.get('dashboard_client_group_key')
    # Old/manual filings may have no persisted presentation group key. The
    # resolved vendor customer is a stable client identity, unlike display text.
    if not client or ':name:' in client:
        client = 'ftw-customer:'+str(values[0])
    return [filing.workspace_id,client,*values]


def _canonical(field):
    key = SCHEDULE_A_REFERENCE_RULE_MAP.get(field.mapped_rule_key,field.mapped_rule_key)
    return key if key in SHARED_RULES else None


class SharedWorksheetDecisions:
    def __init__(self, repo):
        self.repo = repo
        self.records = AtomicRecords(repo,'shared_plan_field_decisions')

    async def checkpoint(self, snapshot, operation):
        """Retain the pre-edit conflict if the field-save acknowledgement is lost."""
        if not operation:
            return snapshot
        jobs=AtomicRecords(self.repo,'field_decision_jobs')
        job=await jobs.get(operation['operation_id'])
        if not job or job.get('state')!='VERIFYING':
            raise ValueError('The field decision no longer owns its verification command.')
        if job.get('shared_decision_snapshot'):
            return job['shared_decision_snapshot']
        if snapshot:
            snapshot={**snapshot,'created_at':job['created_at'],'actor':job.get('actor') or {}}
            saved=await jobs.update(job['_id'],{'shared_decision_snapshot':snapshot},
                where={'state':'VERIFYING','owner':job.get('owner'),'shared_decision_snapshot':None})
            if not saved:
                raise ValueError('The shared field choice could not be durably recorded.')
        return snapshot

    async def extract_worksheet(self, filing, content, file_name, rule_version, extractor):
        import re
        from app.repositories import dashboard_sharefile_company_identity
        identity = dashboard_sharefile_company_identity(filing.model_dump())
        client = filing.dashboard_client_group_key or identity.get('dashboard_client_group_key') or filing.id
        source_sha = hashlib.sha256(content).hexdigest()
        year = re.search(r'\b20\d{2}\b',file_name)
        key = _hash([filing.workspace_id,client,source_sha,rule_version,
            file_name.rsplit('.',1)[-1].lower(),year[0] if year else None,'worksheet-parser-2026-12-11'])
        cache = AtomicRecords(self.repo,'plan_worksheet_extraction_cache')
        saved = await cache.get(key)
        if saved:
            result = NormalizedExtractionResult.model_validate(saved['result'])
        else:
            result = await extractor.extract_document(content,file_name,DocumentType.PLAN_WORKSHEET)
            # Cache successful local parsing, never an empty result, a provider
            # fallback or an uncertain provider job that would need resumption.
            if result.fields and result.provider == 'Plan Worksheet local parser':
                await cache.insert(key,{'created_at':datetime.utcnow(),'source_sha256':source_sha,
                    'result':result.model_dump(mode='json')})
        result = result.model_copy(deep=True)
        if isinstance(result.raw,dict):
            result.raw={**result.raw,'worksheet_cache':{'key':key,'source_sha256':source_sha,'hit':bool(saved)}}
        return result

    @staticmethod
    def capture(filing, field, review, payload, actor=None):
        if not field or not review or payload.mark_missing:
            return None
        key = _canonical(field)
        # Carrier-specific source readings cannot establish a worksheet-wide
        # decision. A same-value worksheet mirror can reuse one later.
        if not key or field.source_document_type != 'PLAN_WORKSHEET':
            return None
        target = {'ftw_customer_id':review.ftw_customer_id,'ftw_plan_id':review.ftw_plan_id,'year':review.year}
        scope = _scope(filing,target)
        row = next((r for r in review.fields if r.field_id == field.id),None)
        if not scope or not row or not row.current_value.strip() or not row.proposed_value.strip():
            return None
        if ((field.selected_source=='SCHEDULE_A' or row.selected_source=='SCHEDULE_A')
                and values_meaningfully_different(field.value,row.proposed_value,tag=resolve_ftw_tag(field))):
            return None  # A carrier-only override is not a shared worksheet choice.
        return {'scope':scope,'rule_key':key,'source_value':field.value,'current_value':row.current_value,
            'choice':payload.decision,'approved_value':payload.proposed_value,'origin_filing_id':filing.id,
            'origin_field_id':field.id,'actor':actor or {},'created_at':datetime.utcnow()}

    async def publish(self, snapshot, operation_id=None):
        if not snapshot:
            return
        if operation_id:
            operation = await AtomicRecords(self.repo,'field_decision_jobs').get(operation_id)
            if not operation or operation['state'] != 'SAVED':
                return
        key = _hash([snapshot['scope'],snapshot['rule_key']])
        value = {**snapshot,'origin_operation_id':operation_id,'state':'VERIFIED'}
        previous = await self.records.insert(key,value)
        # Idempotent retries cannot replace a more recently verified choice.
        if previous.get('created_at') <= snapshot['created_at']:
            saved = await self.records.update(key,value,where={'created_at':previous.get('created_at')})
            if saved:
                await self._enqueue_siblings(saved)

    async def _enqueue_siblings(self, record):
        scope = record['scope']
        target = {'ftw_customer_id':scope[2],'ftw_plan_id':scope[3],'year':scope[4]}
        if hasattr(self.repo,'db'):
            rows = await self.repo.db.ftwilliams_reviews.find(target,{'filing_id':1}).to_list(10000)
            ids = [r['filing_id'] for r in rows]
        else:
            ids = [r.filing_id for r in self.repo.ftwilliams_reviews.values()
                if r.ftw_customer_id==scope[2] and r.ftw_plan_id==scope[3] and r.year==scope[4]]
        jobs = AtomicRecords(self.repo,'shared_plan_refresh_operations')
        for fid in set(ids)-{record['origin_filing_id']}:
            filing = await self.repo.get_filing(fid)
            if (not filing or filing.status in {'DELETED','SUPERSEDED'} or filing.schedule_a_group_ids
                    or _scope(filing,target) != scope):
                continue
            key = _hash([record['_id'],record['created_at'],fid])
            await jobs.insert(key,{'filing_id':fid,'scope':scope,'record_id':record['_id'],
                'decision_created_at':record['created_at'],'state':'QUEUED','owner':None,'lease_until':None,
                'retry_at':None,'created_at':datetime.utcnow()})

    async def process_refresh_once(self, review_service=None):
        from app.services.field_decisions import FieldDecisionService
        from app.services.ftwilliams_review import FTWilliamsReviewService
        from app.api.filings import continue_ftw_automation
        jobs = AtomicRecords(self.repo,'shared_plan_refresh_operations')
        now = datetime.utcnow()
        pending = await jobs.find({'state':{'$in':['QUEUED','RUNNING']},'$and':[
            {'$or':[{'owner':None},{'lease_until':None},{'lease_until':{'$lte':now}}]},
            {'$or':[{'retry_at':None},{'retry_at':{'$lte':now}}]}]},100)
        for job in pending:
            if ((job.get('retry_at') and job['retry_at']>now)
                    or job.get('owner') and job.get('lease_until') and job['lease_until']>now):
                continue
            owner=str(uuid4())
            claimed=await jobs.update(job['_id'],{'owner':owner,'state':'RUNNING','lease_until':now+timedelta(seconds=90)},
                where={'state':job['state'],'owner':job.get('owner'),'lease_until':job.get('lease_until')})
            if not claimed:
                continue
            heartbeat = asyncio.create_task(self._refresh_heartbeat(jobs,job['_id'],owner,asyncio.current_task()))
            try:
                record=await self.records.get(job['record_id'])
                filing=await self.repo.get_filing(job['filing_id'])
                target={'ftw_customer_id':job['scope'][2],'ftw_plan_id':job['scope'][3],'year':job['scope'][4]}
                if (not record or record['created_at'] != job['decision_created_at'] or not filing
                        or filing.status in {'DELETED','SUPERSEDED'} or _scope(filing,target)!=job['scope']):
                    await jobs.update(job['_id'],{'state':'STALE','owner':None,'lease_until':None},where={'owner':owner})
                    return True
                if filing.import_reprocessing_job_id or await FieldDecisionService(self.repo).pending(filing.id):
                    await jobs.update(job['_id'],{'state':'QUEUED','owner':None,'lease_until':None,
                        'retry_at':now+timedelta(seconds=2)},where={'owner':owner})
                    return True
                service=review_service or FTWilliamsReviewService()
                review=await service.prepare_review(filing.id,send_queries=True,reuse_current_snapshot=False)
                fresh_target={'ftw_customer_id':review.ftw_customer_id,'ftw_plan_id':review.ftw_plan_id,'year':review.year}
                if _scope(filing,fresh_target)!=job['scope']:
                    await jobs.update(job['_id'],{'state':'STALE','owner':None,'lease_until':None},where={'owner':owner})
                    return True
                await continue_ftw_automation(filing.id,review,propagate_failure=True)
                await jobs.update(job['_id'],{'state':'SUCCEEDED','owner':None,'lease_until':None},where={'owner':owner})
                return True
            except asyncio.CancelledError:
                raise
            except Exception:
                await jobs.update(job['_id'],{'state':'QUEUED','owner':None,'lease_until':None,
                    'retry_at':datetime.utcnow()+timedelta(seconds=30)},where={'owner':owner})
                return True
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat,return_exceptions=True)
        return False

    @staticmethod
    async def _refresh_heartbeat(jobs, job_id, owner, task):
        while True:
            await asyncio.sleep(15)
            try:
                saved=await jobs.update(job_id,{'lease_until':datetime.utcnow()+timedelta(seconds=90)},where={'owner':owner})
            except Exception:
                saved=None
            if not saved:
                task.cancel('send-operation-lease-lost')
                return

    async def assert_current(self, review, operation):
        """A newer shared approval must never be overwritten by an old preview."""
        form='FORM_5500' if operation=='update_5500' else 'SCHEDULE_A'
        for row in review.fields:
            if not (row.shared_decision_id and row.changed and row.update_included and row.form_type==form):
                continue
            record=await self.records.get(row.shared_decision_id)
            if not record or record.get('state')!='VERIFIED' or str(record['created_at'])!=row.shared_decision_version:
                raise ValueError('The shared plan choice changed. Refresh before sending.')

    @staticmethod
    def capture_year(filing, fields, review, resolution, selected_begin, selected_end):
        worksheet={f.mapped_rule_key for f in fields if f.source_document_type=='PLAN_WORKSHEET'}
        if not set(YEAR_RULES).issubset(worksheet):
            return None
        target = {'ftw_customer_id':review.ftw_customer_id,'ftw_plan_id':review.ftw_plan_id,'year':review.year}
        scope = _scope(filing,target)
        current_schedule = next((r.get('query_results',{}) for r in review.schedule_a_records
            if str(r.get('ftw_seq_no')) == str(review.ftw_seq_no)),{})
        context = _year_context(fields,review.form_5500_current_values,current_schedule)
        if not scope or not all(context[:4]):
            return None
        return {'scope':scope,'rule_key':'__plan_year__','year_context':context,
            'choice':str(getattr(resolution,'value',resolution)),'approved_values':[selected_begin,selected_end],
            'origin_filing_id':filing.id,'created_at':datetime.utcnow()}

    async def _apply_year(self, scope, fields, parent, schedule):
        record = await self.records.get(_hash([scope,'__plan_year__']))
        relevant = [f for f in fields if SCHEDULE_A_REFERENCE_RULE_MAP.get(f.mapped_rule_key,f.mapped_rule_key) in YEAR_RULES]
        context=_year_context(fields,parent,schedule)
        original=record.get('year_context',[]) if record else []
        approved=[normalize_compare_value(v) for v in record.get('approved_values',[])] if record else []
        same_context=bool(len(original)==6 and context[:2]==original[:2]
            and context[2:4] in [original[2:4],approved] and context[4:6] in [original[4:6],approved])
        if (not record or record.get('state') != 'VERIFIED' or not relevant
                or any(f.status in {'EDITED','IGNORED'} or f.keep_current_context or f.pending_decision_id for f in relevant)
                or not same_context):
            return fields
        result = []
        for field in fields:
            canonical = SCHEDULE_A_REFERENCE_RULE_MAP.get(field.mapped_rule_key,field.mapped_rule_key)
            if canonical in YEAR_RULES:
                field=field.model_copy(deep=True,update={
                    'proposed_value':record['approved_values'][YEAR_RULES.index(canonical)],
                    'status':ExtractedFieldStatus.EDITED,'selected_source':'SHARED_REVIEWER',
                    'shared_decision_id':record['_id'],'shared_year_resolution':record['choice'],
                    'shared_decision_version':str(record['created_at']),
                    'status_reason':'Verified shared plan-year pair reused for this identical conflict.'})
            result.append(field)
        return result

    async def apply(self, filing, fields, target, current_5500, current_schedule_a, *, current_complete):
        scope = _scope(filing,target)
        if not scope or not current_complete:
            return fields
        fields = await self._apply_year(scope,fields,current_5500,current_schedule_a)
        result = []
        for field in fields:
            key = _canonical(field)
            if (not key or field.pending_decision_id or field.status in {'EDITED','IGNORED'}
                    or field.keep_current_context or not str(field.proposed_value or '').strip()):
                result.append(field); continue
            record = await self.records.get(_hash([scope,key]))
            if not record or record.get('state') != 'VERIFIED':
                result.append(field); continue
            origin = record.get('origin_operation_id')
            if origin:
                operation = await AtomicRecords(self.repo,'field_decision_jobs').get(origin)
                if not operation or operation['state'] != 'SAVED':
                    result.append(field); continue
            current = resolve_ftw_current_value(field, current_5500 if field.form_type == 'FORM_5500' else current_schedule_a)
            allowed_current=[record['current_value']]
            if record['choice']!='KEEP_CURRENT':
                allowed_current.append(record['approved_value'])
            tag=resolve_ftw_tag(field)
            if (values_meaningfully_different(field.proposed_value,record['source_value'],tag=tag)
                    or all(values_meaningfully_different(current,allowed,tag=tag) for allowed in allowed_current)):
                result.append(field); continue
            result.append(field.model_copy(deep=True,update={
                'proposed_value':current if record['choice']=='KEEP_CURRENT' else record['approved_value'],
                'status':ExtractedFieldStatus.EDITED,'selected_source':'SHARED_REVIEWER',
                'shared_decision_id':record['_id'],
                'shared_decision_version':str(record['created_at']),
                'status_reason':'Verified shared plan decision reused for this identical field conflict.'}))
        return result
