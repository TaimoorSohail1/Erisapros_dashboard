"""Reuse verified plan choices only for the same scoped value conflict."""
from datetime import datetime
import hashlib
import json
from app.models import ExtractedFieldStatus
from app.models import DocumentType, NormalizedExtractionResult
from app.services.atomic_records import AtomicRecords
from app.services.automatic_update_policy import SCHEDULE_A_REFERENCE_RULE_MAP
from app.services.ftwilliams_tags import normalize_compare_value, resolve_ftw_current_value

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
        return {'scope':scope,'rule_key':key,'source_value':row.proposed_value,'current_value':row.current_value,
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
            await self.records.update(key,value,where={'created_at':previous.get('created_at')})

    @staticmethod
    def capture_year(filing, fields, review, resolution, selected_begin, selected_end):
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
        if (not record or record.get('state') != 'VERIFIED' or not relevant
                or any(f.status in {'EDITED','IGNORED'} or f.keep_current_context or f.pending_decision_id for f in relevant)
                or _year_context(fields,parent,schedule) != record['year_context']):
            return fields
        result = []
        for field in fields:
            canonical = SCHEDULE_A_REFERENCE_RULE_MAP.get(field.mapped_rule_key,field.mapped_rule_key)
            if canonical in YEAR_RULES:
                field=field.model_copy(deep=True,update={
                    'proposed_value':record['approved_values'][YEAR_RULES.index(canonical)],
                    'status':ExtractedFieldStatus.EDITED,'selected_source':'SHARED_REVIEWER',
                    'shared_decision_id':record['_id'],'shared_year_resolution':record['choice'],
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
            if (normalize_compare_value(field.proposed_value) != normalize_compare_value(record['source_value'])
                    or normalize_compare_value(current) != normalize_compare_value(record['current_value'])):
                result.append(field); continue
            result.append(field.model_copy(deep=True,update={
                'proposed_value':current if record['choice']=='KEEP_CURRENT' else record['approved_value'],
                'status':ExtractedFieldStatus.EDITED,'selected_source':'SHARED_REVIEWER',
                'shared_decision_id':record['_id'],
                'status_reason':'Verified shared plan decision reused for this identical field conflict.'}))
        return result
