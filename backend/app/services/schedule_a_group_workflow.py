"""Independent review states under one original uploaded package.

Child records are source views, not duplicate uploads or dashboard packages.
The original fields and receipts remain on the parent. Each source group has
its own fields, FTW destination, broker proof, policy decision and receipt.
"""
import asyncio
import hashlib
from io import BytesIO
import json
import re
from pathlib import PurePath
from uuid import uuid4

from app.models import (AuditLog,DocumentType,ExtractedFieldStatus,Filing,FilingStatus,FormType,
    FTWAutomationStatus,FTWilliamsReview,FTWilliamsReviewStatus,FTWilliamsStatusItem,
    ScheduleASourceGroupContext,ScheduleASourceGroupSummary,RawExtraction)
from app.services.automation_validation import source_binding
from app.services.schedule_a_source_groups import corroborated_partition,source_view_key,decode_source_view,materialize_source_view
from app.services.storage import StorageService


def group_filing_id(filing):
    context=filing.schedule_a_source_group
    if not filing.schedule_a_parent_filing_id or not context:raise ValueError('Source group parent and context are required.')
    return hashlib.sha256(json.dumps([filing.schedule_a_parent_filing_id,context.original_source_sha256,
        context.group_key,context.pages],separators=(',',':')).encode()).hexdigest()[:24]


def _has_reviewer_choice(field):
    reason=field.status_reason or ''
    automatic_ignore=field.status==ExtractedFieldStatus.IGNORED and reason in {
        'Field rule is marked ignore.',
        'Represented by the structured Schedule A broker rows and excluded from filing-level scalar review.'}
    return bool(field.status==ExtractedFieldStatus.EDITED
        or (field.status==ExtractedFieldStatus.IGNORED and not automatic_ignore)
        or field.keep_current_context or re.search(
            r'\b(?:marked missing by|(?:edited|confirmed|corrected|selected) by (?:the )?(?:reviewer|user)|manually (?:edited|corrected|selected)|client[- ]approved|the client approved)\b',reason,re.I)
        or any(v.status=='PASS' and re.search(r'client[- ]approved|the client approved',v.reason or '',re.I)
               for v in field.validation_results))


def parent_field_binding(fields,*,include_processing_metadata=False):
    # This persisted binding predates automatic-selection annotations. Adding
    # their model defaults must not invalidate an unchanged original packet.
    # Values, evidence and reviewer choices remain part of the bound payload.
    excluded={'id','filing_id','created_at','updated_at',
        'decision_revision','pending_decision_id','applied_decision_id'}
    if not include_processing_metadata:
        excluded|={'selected_source','selected_source_field_id','processing_warnings'}
    payload=[f.model_dump(mode='json',exclude=excluded) for f in fields]
    payload.sort(key=lambda v:json.dumps(v,sort_keys=True))
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _parent_field_binding_matches(fields,binding):
    # Accept the short-lived full-schema binding too, without rewriting its
    # source context or relaxing any source/value/reviewer comparison.
    return binding in {parent_field_binding(fields),
        parent_field_binding(fields,include_processing_metadata=True)}


def group_documents(documents,selected,*,name,key,sha,size):
    # Child views must never be rediscovered as ShareFile intake packages.
    # Filing year is comparison context, not ShareFile intake identity. Losing
    # it sends fiscal-year child views to the policy-ending/default year.
    identity_keys={'document_type','file_name','content_type','file_size','s3_key','s3_bucket','storage_path','source_sha256','filing_year'}
    return [{**{k:v for k,v in d.items() if k in identity_keys},
        **({'file_name':name,'s3_key':key,'source_sha256':sha,'file_size':size} if d is selected else {})}
        for d in documents]


def group_ocr_reads(evidence,original_sha,view_sha,pages):
    """Remap a retained read of exact original pages, preserving its provenance."""
    positions={page:i+1 for i,page in enumerate(pages)}
    return [{**read,'page':positions[read['page']],'source_sha256':view_sha,
        'original_source_sha256':original_sha,'original_page':read['page'],
        'source_view_pages':list(pages)} for read in (evidence or {}).get('local_ocr_source_reads',[])
        if read.get('source_sha256')==original_sha and read.get('page') in positions
        and read.get('psm') in {4,6} and isinstance(read.get('text'),str)]


def source_group_matching_fields(fields,benefit):
    """An explicit, corroborated group benefit is matching evidence only.

    It is never persisted as an extracted field or added to an update XML.
    """
    import re
    tags=[tag for expression,tag in (
        (r'\bLIFE\b','LifeInsurInd'),(r'\bLONG\s*TERM\s+DISABILITY\b','LongTermDisabInd'),
        (r'\b(?:TEMPORARY|SHORT\s*TERM)\s+DISABILITY\b','TempDisabInd'),
        (r'\bDENTAL\b','DentalInd'),(r'\bVISION\b','VisionInd'))
        if re.search(expression,benefit or '',re.I)]
    if len(tags)!=1:return fields
    from app.models import ExtractedField
    return [*fields,ExtractedField(filing_id=fields[0].filing_id if fields else '',
        source_field_name='Corroborated source group benefit',normalized_field_name='source_group_benefit',
        xml_tag=tags[0],value='1',proposed_value='1',form_type=FormType.SCHEDULE_A)]


def source_group_eligible_statuses(statuses,benefit,review,year,*,verified_sequence=None):
    """Unknown benefit flags cannot silently bind a different source group.

    A receipt for this child's actual Schedule A write establishes its own
    destination even when FTW omits benefit flags. This is matching context,
    never manufactured vendor data or a new extraction value.
    """
    tags={f.xml_tag for f in source_group_matching_fields([],benefit)}
    if len(tags)!=1:return statuses
    from app.services.ftwilliams_review import FTWilliamsReviewService as Review
    benefit_tags={'HealthInd','DentalInd','VisionInd','LifeInsurInd','LongTermDisabInd','TempDisabInd'}
    receipt=review.update_receipt if review else None
    own_sequence=str(verified_sequence or '') or (str(receipt.ftw_seq_no or '') if (receipt and 'SCHEDULE_A' in receipt.action
        and receipt.year==str(year) and review.update_verification_success is True) else '')
    eligible=[]
    for status in statuses:
        current={tag for tag in benefit_tags if Review._indicator_is_true(status.query_results.get(tag))}
        if (current and not tags.isdisjoint(current)) or (not current and own_sequence
                and str(status.ftw_seq_no or '')==own_sequence):
            eligible.append(status)
    return eligible


async def preserve_shared_current_choices(repo,parent,parent_review,child,child_review,parent_fields,child_fields):
    """Carry only verified choices for the same shared Form 5500 target."""
    if not parent_review or not child_review:return
    from app.services.ftwilliams_review import FTWilliamsReviewService as Review
    from app.services.ftwilliams_tags import resolve_ftw_current_value
    target=lambda r:(r.ftw_customer_id,r.ftw_plan_id,r.year)
    if target(parent_review)!=target(child_review) or not all(target(parent_review)):return
    originals={f.mapped_rule_key:f for f in parent_fields if f.form_type==FormType.FORM_5500 and f.mapped_rule_key}
    comparisons={c.field_id:c for c in parent_review.fields if c.form_type==FormType.FORM_5500}
    for field in child_fields:
        original=originals.get(field.mapped_rule_key)
        comparison=comparisons.get(original.id) if original else None
        if (field.form_type!=FormType.FORM_5500 or not original or not original.keep_current_context
                or not comparison or not comparison.current_value.strip()
                or original.keep_current_context!=Review.current_preservation_context(parent,original,parent_review,comparison.current_value)):
            continue
        current=resolve_ftw_current_value(field,child_review.form_5500_current_values)
        if current!=comparison.current_value:continue
        context=Review.current_preservation_context(child,field,child_review,current)
        await repo.update_field(child.id,field.id,field.proposed_value,status=field.status,
            status_reason=field.status_reason,keep_current_context=context)


async def assert_group_current(filing,repo,*,require_ready=True,allow_import_refresh=False):
    if not filing.schedule_a_parent_filing_id:return
    context=filing.schedule_a_source_group
    parent=await repo.get_validation_filing(filing.schedule_a_parent_filing_id)
    from app.services.import_outbox import active_import_processing
    if (parent and parent.import_reprocessing_job_id and not allow_import_refresh
            and active_import_processing.get() != (parent.id, parent.import_reprocessing_job_id)):
        raise ValueError('The original package is being refreshed; wait for its Schedule A views to finish.')
    if (not context or not parent or parent.schedule_a_parent_filing_id
            or parent.status in {FilingStatus.DELETED,FilingStatus.SUPERSEDED,FilingStatus.REJECTED}
            or source_binding(parent)!=context.parent_source_binding
            or not _parent_field_binding_matches(await repo.list_fields(parent.id),context.parent_field_binding)
            or filing.id not in parent.schedule_a_group_ids):
        raise ValueError('The original source or parent reviewer choices changed; recheck its Schedule A groups before updating.')
    if require_ready and (not context.ready or parent.schedule_a_grouping_state!='READY'):
        raise ValueError('Source groups are still being prepared; no group update is authorized yet.')


def _independent_pages(content):
    import pdfplumber
    from app.services.schedule_a_pdf_source import source_page
    with pdfplumber.open(BytesIO(content)) as document:
        return [(i+1,source_page(p).extract_text(layout=True,x_density=2,y_density=3) or '') for i,p in enumerate(document.pages)]



def _seed_review(parent_review,child,fields):
    if not parent_review:return None
    from app.services.ftwilliams_review import FTWilliamsReviewService
    service=FTWilliamsReviewService()
    keys=('configured','current_query_sent','current_query_success','current_query_complete','query_state',
        'current_year_exists','bring_forward_required','ftw_editable','ftw_locked_status','ftw_signed_status','ftw_filing_status',
        'comparison_year','comparison_year_source','customer_id','plan_id','year','ftw_customer_id','ftw_plan_id',
        'ftw_browser_customer_id','ftw_browser_plan_id','browser_mapping_confirmed','plan_lookup','form_5500_current_values',
        'schedule_a_records','query_request_xml','query_response_xml','query_access_verified')
    seed=FTWilliamsReview(filing_id=child.id,**{key:getattr(parent_review,key) for key in keys})
    statuses=[FTWilliamsStatusItem(ftw_seq_no=str(r.get('ftw_seq_no') or r.get('seq_no') or ''),
        query_results=r.get('query_results') or {},query_subparts=r.get('query_subparts') or {}) for r in seed.schedule_a_records]
    matching_fields=source_group_matching_fields(fields,child.schedule_a_source_group.benefit)
    winner=service._match_schedule_a_status(matching_fields,statuses)
    if winner:
        seed.ftw_seq_no=winner.ftw_seq_no
        seed.schedule_a_match={**service._schedule_match_payload(winner,matching_fields),'source':'AUTO_SOURCE_GROUP'}
        seed.schedule_a_current_values=dict(winner.query_results)
    seed.schedule_a_candidates=[service._schedule_match_payload(s,matching_fields) for s in statuses]
    seed.source_context_sha256=service.source_context_sha256(child)
    return seed


async def create_schedule_a_groups(repo,filing_id,*,content=None,pages=None):
    from app.services.extractor import extract_pdf_layout_text_pages,extract_pdf_text_pages,local_schedule_a_pdf_result,extract_schedule_a_classification_signals
    from app.services.schedule_a_final_evidence import attach_final_field_evidence
    from app.services.field_rule_admin import FieldRuleService
    from app.services.mapping import map_extraction_to_rules
    from app.services.schedule_a_extraction_pipeline import resolve_schedule_a_result
    parent=await repo.get_validation_filing(filing_id)
    if not parent or parent.schedule_a_parent_filing_id:return []
    if parent.automation_status==FTWAutomationStatus.COMPLETED:return []
    if parent.status in {FilingStatus.DELETED,FilingStatus.SUPERSEDED,FilingStatus.REJECTED}:return []
    fields=await repo.list_fields(parent.id)
    if parent.schedule_a_group_ids and parent.schedule_a_grouping_state=='READY':
        children=await repo.get_filings_by_ids(set(parent.schedule_a_group_ids))
        by_id={c.id:c for c in children}
        ordered=[by_id[fid] for fid in parent.schedule_a_group_ids if fid in by_id]
        if len(ordered)!=len(parent.schedule_a_group_ids):raise ValueError('A source group is unavailable; restore its review state before continuing.')
        for child in ordered:await assert_group_current(child,repo)
        return ordered
    documents=[d for d in parent.package_documents if d.get('document_type')=='SCHEDULE_A']
    if len(documents)!=1 or not documents[0].get('file_name','').lower().endswith('.pdf'):return []
    document=documents[0]
    if content is None:
        content=await asyncio.to_thread(StorageService().load_pdf,document['s3_key'],document.get('s3_bucket') or parent.s3_bucket,document.get('storage_path'))
    digest=hashlib.sha256(content).hexdigest()
    if digest!=document.get('source_sha256'):raise ValueError('Original source identity changed before grouping.')
    pages=pages or await asyncio.to_thread(extract_pdf_layout_text_pages,content)
    independent=await asyncio.to_thread(_independent_pages,content)
    evidence=await repo.source_verification_evidence(parent.id,document['file_name'],digest)
    from app.services.schedule_a_hybrid_pages import complete_hybrid_pages,missing_source_pages,read_missing_source_pages
    reads=(evidence or {}).get('local_ocr_source_reads') or []
    completed=await asyncio.to_thread(complete_hybrid_pages,content,pages,independent,reads)
    if completed is None:
        missing=await asyncio.to_thread(missing_source_pages,content,pages,independent)
        if not missing:return []
        fresh=await asyncio.to_thread(read_missing_source_pages,content,document['s3_key'],missing)
        if not fresh:return []
        reads=[read for read in reads if read.get('page') not in missing]+fresh
        completed=await asyncio.to_thread(complete_hybrid_pages,content,pages,independent,reads)
        if completed is None:return []
        evidence={**(evidence or {}),'local_ocr_source_reads':reads}
    pages,independent=completed
    from app.services.contract_packet_source import corroborated_contract_packets
    packet_selections = corroborated_contract_packets(pages,independent)
    groups = [packet.group() for packet in packet_selections] if packet_selections else corroborated_partition(pages,independent)
    if not groups:
        from app.services.schedule_a_source_groups import corroborated_native_group_roles
        groups=await asyncio.to_thread(corroborated_native_group_roles,content,pages,independent)
    if len(groups)<2:return []
    parent_review=await repo.get_ftwilliams_review(parent.id)
    if parent_review and not verified_form_only_outcome(parent_review) and (parent_review.active_failure or parent_review.update_attempted_count
        or parent_review.update_receipt or parent_review.status in {FTWilliamsReviewStatus.UPDATE_SENT,FTWilliamsReviewStatus.UPDATE_UNKNOWN,FTWilliamsReviewStatus.UPDATE_FAILED}):
        raise ValueError('Resolve the existing FT Williams update outcome before separating its source schedules.')
    roster=parent.schedule_a_broker_roster
    reviewer_events={'FTWILLIAMS_SCHEDULE_A_BROKER_ROWS_UPDATED','FTWILLIAMS_SCHEDULE_A_BROKERS_MATCHED',
        'SCHEDULE_A_BROKER_REVIEW_CONFIRMED','SCHEDULE_A_BROKER_IDENTITY_CONFIRMED'}
    existing_audits=await repo.list_audit_logs(parent.id)
    if ((roster and (roster.reviewer_confirmation or roster.identity_reviews))
            or any(a.event in reviewer_events for a in existing_audits)
            or any(v.validator.startswith('reviewer_') and v.status=='PASS'
                for row in parent.schedule_a_broker_rows for v in row.validation_results)):
        raise ValueError('Assign the existing broker reviewer choices to their source Schedule A before separating this packet.')
    if parent_review and str((parent_review.schedule_a_match or {}).get('source') or '').upper()=='MANUAL':
        raise ValueError('Assign the existing reviewer-selected destination to its source Schedule A before separating this packet.')
    # A parent Schedule A choice has no safe sibling destination until its
    # ownership is known. Never copy it into every child or erase it.
    if any(_has_reviewer_choice(f) and f.form_type==FormType.SCHEDULE_A for f in fields):
        raise ValueError('Assign the existing Schedule A reviewer choices to their source group before separating this packet.')
    lease='source-groups-'+str(uuid4())
    if not await repo.try_acquire_automation_lease(parent.id,lease,3600):raise ValueError('Another operation owns this source package; retry grouping when it finishes.')
    try:
        current=await repo.get_validation_filing(parent.id)
        field_binding=parent_field_binding(await repo.list_fields(parent.id))
        original_binding=source_binding(parent)
        if source_binding(current)!=original_binding or field_binding!=parent_field_binding(fields):raise ValueError('Original source changed while grouping started.')
        await repo.update_filing(parent.id,{'schedule_a_grouping_state':'PREPARING'})
        rule_snapshot=await FieldRuleService(repo).published_snapshot()
        rules=rule_snapshot.rules;children=[]
        for index,group in enumerate(groups,1):
            key=source_view_key(document['s3_key'],digest,group.pages)
            view=await asyncio.to_thread(materialize_source_view,content,decode_source_view(key))
            sha=hashlib.sha256(view).hexdigest()
            name=f'{PurePath(document["file_name"]).stem} - Schedule A {index}.pdf'
            context=ScheduleASourceGroupContext(group_key=group.group_key,original_source_key=document['s3_key'],
                original_source_sha256=digest,original_file_name=document['file_name'],pages=list(group.pages),view_sha256=sha,
                parent_source_binding=original_binding,parent_field_binding=field_binding,benefit=group.benefit,contract_number=group.contract_number)
            child=Filing(file_name=name,content_type='application/pdf',file_size=len(view),s3_key=key,
                s3_bucket=document.get('s3_bucket') or parent.s3_bucket,storage_path=document.get('storage_path'),
                package_documents=group_documents(parent.package_documents,document,name=name,key=key,sha=sha,size=len(view)),
                package_document_count=parent.package_document_count,workspace_id=parent.workspace_id,
                dashboard_client_name=parent.dashboard_client_name,dashboard_client_group_key=parent.dashboard_client_group_key,
                dashboard_ein=parent.dashboard_ein,dashboard_plan_number=parent.dashboard_plan_number,dashboard_plan_name=parent.dashboard_plan_name,
                intake_source='SOURCE_GROUP',field_rule_set_version=rule_snapshot.version,schedule_a_parent_filing_id=parent.id,
                schedule_a_source_group=context,automation_validation_run_id=await repo.validation_hold_for_filing(parent.id))
            child=await repo.create_source_group_filing(child)
            if not child.schedule_a_source_group.ready:
                existing_fields=await repo.list_fields(child.id)
                if any(_has_reviewer_choice(f) for f in existing_fields):
                    raise ValueError('The preparing source group has reviewer choices; preserve and assign them before rebuilding its extraction.')
                retained=group_ocr_reads(evidence,digest,sha,group.pages)
                normalized=await asyncio.to_thread(local_schedule_a_pdf_result,view,name,rules=rules,retained_ocr_source_reads=retained)
                literal_pages=await asyncio.to_thread(extract_pdf_text_pages,view)
                original_labels=dict(independent)
                labelled_pages=[(i+1,original_labels[p]) for i,p in enumerate(group.pages)]
                attach_final_field_evidence(normalized,[*literal_pages,*labelled_pages])
                from app.services.schedule_a_source_review import apply_source_business_review
                # A flattened layout can hide the printed long NAIC next to
                # its label. Reapply source-fact holds using the corroborated
                # physical pages before first saving a preparing child's fields.
                apply_source_business_review(normalized,labelled_pages)
                from app.services.source_group_roles import select_completed_statement_roles
                normalized=await asyncio.to_thread(select_completed_statement_roles,normalized,labelled_pages,rules,content=view)
                normalized.classification_signals=sorted(set(normalized.classification_signals) | set(
                    await asyncio.to_thread(extract_schedule_a_classification_signals,view,name)))
                if packet_selections:
                    from app.services.contract_packet_source import select_contract_packet
                    selection=next(packet for packet in packet_selections if packet.contract==group.contract_number)
                    normalized=select_contract_packet(normalized,selection,rules,list(group.pages))
                raw=dict(normalized.raw or {})
                raw['local_ocr_source_reads']=raw.get('ocr_source_reads') or retained
                raw['source_group_origin']={'source_sha256':digest,'pages':list(group.pages),'view_sha256':sha}
                normalized.raw=raw
                normalized=resolve_schedule_a_result(normalized,rules=rules)
                if packet_selections:
                    normalized.raw['extraction_stages'] = [*(normalized.raw.get('extraction_stages') or []),
                        {'stage':'final_normalized','source_selection':normalized.raw['contract_table_selection'],
                         'fields':[field.model_dump(mode='json') for field in normalized.fields]}]
                mapped=map_extraction_to_rules(child.id,normalized.fields,FormType.SCHEDULE_A,DocumentType.SCHEDULE_A,rules)
                shared=[f.model_copy(update={'id':None,'filing_id':child.id},deep=True) for f in fields if f.form_type==FormType.FORM_5500]
                # Initializing a preparing group is idempotent. A READY group
                # is never replaced, so later edits and receipts survive retries.
                await repo.replace_fields(child.id,mapped['fields']+shared)
                child=await repo.update_filing(child.id,{'status':mapped['status'],'field_rule_set_version':rule_snapshot.version,'schedule_a_broker_rows':normalized.schedule_a_broker_rows,
                    'schedule_a_broker_roster':normalized.schedule_a_broker_roster,'schedule_a_worksheet_summaries':normalized.schedule_a_worksheet_summaries,
                    'schedule_a_classification_signals':normalized.classification_signals})
                seed=_seed_review(parent_review,child,await repo.list_fields(child.id))
                if seed:
                    await repo.upsert_ftwilliams_review(seed)
                    await preserve_shared_current_choices(repo,parent,parent_review,child,seed,fields,await repo.list_fields(child.id))
                await repo.add_raw_extraction(RawExtraction(filing_id=child.id,provider=normalized.provider,
                    raw={'file_name':name,'document_type':'SCHEDULE_A','raw':normalized.raw,
                         'schedule_a_worksheet_summaries':[s.model_dump(mode='json') for s in normalized.schedule_a_worksheet_summaries]}))
                # Preserve fully initialized children on a later sibling
                # failure. Parent PREPARING still blocks every child write.
                child=await repo.update_filing(child.id,{'schedule_a_source_group':child.schedule_a_source_group.model_copy(update={'ready':True})})
            children.append(child)
        current=await repo.get_validation_filing(parent.id)
        if source_binding(current)!=original_binding or parent_field_binding(await repo.list_fields(parent.id))!=field_binding:
            raise ValueError('Original source or reviewer choices changed while groups were prepared.')
        await repo.update_filing(parent.id,{'schedule_a_group_ids':[c.id for c in children]})
        ready=[]
        for child in children:
            context=child.schedule_a_source_group.model_copy(update={'ready':True})
            ready.append(await repo.update_filing(child.id,{'schedule_a_source_group':context}))
        await repo.update_filing(parent.id,{'schedule_a_grouping_state':'READY'})
        await repo.add_audit(AuditLog(filing_id=parent.id,event='SCHEDULE_A_SOURCE_GROUPS_CREATED',
            message='Separate Schedule A views created under the original package; no duplicate source upload or FT Williams write.',
            details={'source_sha256':digest,'groups':[{'filing_id':c.id,'pages':c.schedule_a_source_group.pages} for c in ready]}))
        return ready
    finally:await repo.release_automation_lease(parent.id,lease)


def verified_form_only_outcome(review):
    """A verified shared-form-only receipt does not own a Schedule A policy.

    The receipt stays on the original parent. Unknown/rejected/partly verified
    outcomes and any Schedule A write remain protected by the existing guard.
    """
    receipt = review.update_receipt
    return bool(receipt and receipt.action == 'FORM_5500_UPDATED'
        and review.status == FTWilliamsReviewStatus.UPDATE_SENT
        and review.update_verification_success is True and not review.active_failure
        and not review.update_verification_mismatches and not review.update_xml_schedule_a
        and not receipt.ftw_seq_no and not receipt.contract_number)


async def group_summaries(repo,parent):
    children=await repo.get_filings_by_ids(set(parent.schedule_a_group_ids))
    by_id={c.id:c for c in children}
    summaries=[]
    for i,fid in enumerate(parent.schedule_a_group_ids):
        child=by_id.get(fid)
        context=child.schedule_a_source_group if child else None
        if not child or not context:
            summaries.append(ScheduleASourceGroupSummary(filing_id=fid,label=f'Schedule A {i+1}',pages=[],
                ready=False,decision_required_count=1,automation_status=FTWAutomationStatus.ACTION_NEEDED,
                automation_reasons=['This source group is unavailable; restore its review state before continuing.']))
            continue
        summaries.append(ScheduleASourceGroupSummary(filing_id=child.id,label=context.benefit or f'Schedule A {i+1}',
            pages=context.pages,benefit=context.benefit,contract_number=context.contract_number,
            ready=context.ready and parent.schedule_a_grouping_state=='READY',decision_required_count=child.decision_required_count,
            automation_status=child.automation_status,automation_reasons=child.automation_reasons))
    return summaries


async def prepare_group_reviews(repo,parent,service,*,send_queries):
    reviews=[];failures=0
    for fid in parent.schedule_a_group_ids:
        child=await repo.get_filing(fid)
        if child and child.automation_status==FTWAutomationStatus.COMPLETED:
            review=await repo.get_ftwilliams_review(fid)
        else:
            try:
                review=await service.prepare_review(fid,send_queries=send_queries,reuse_current_snapshot=send_queries)
            except Exception as exc:
                failures+=1
                await repo.update_filing(fid,{'automation_status':FTWAutomationStatus.ACTION_NEEDED,
                    'automation_reasons':[str(exc)],'automation_next_action':'REVIEW_SOURCE_GROUP'})
                await repo.add_audit(AuditLog(filing_id=fid,event='SCHEDULE_A_GROUP_REVIEW_FAILED',
                    message='This Schedule A could not be refreshed; eligible siblings remain independent.',details={'error':str(exc)}))
                continue
        if review:reviews.append(review)
    # The parent is an overview. Do not replace its original comparison or
    # receipt with the last child's data, nor construct a combined XML payload.
    await sync_group_overview(repo,parent.id)
    return FTWilliamsReview(filing_id=parent.id,configured=bool(reviews) and all(r.configured for r in reviews),
        decision_required_count=sum(r.decision_required_count for r in reviews)+failures,
        blocked_field_count=sum(r.blocked_field_count for r in reviews),will_update_count=sum(r.will_update_count for r in reviews))


async def run_group_automation(service,parent):
    from app.models import FTWAutomationDecision
    decisions=[]
    for fid in parent.schedule_a_group_ids:
        try:
            decision=await service.run(fid,review=await service.repo.get_ftwilliams_review(fid))
        except Exception as exc:
            decision=FTWAutomationDecision(status=FTWAutomationStatus.ACTION_NEEDED,eligible=False,
                reasons=[str(exc)],next_action='REVIEW_SOURCE_GROUP',policy_version=service.settings.ftw_automation_policy_version)
            await service.repo.update_filing(fid,{'automation_status':decision.status,'automation_reasons':decision.reasons,'automation_next_action':decision.next_action})
        decisions.append(decision)
    all_completed=bool(decisions) and all(d.status==FTWAutomationStatus.COMPLETED for d in decisions)
    can_proceed=lambda d:d.eligible or d.status==FTWAutomationStatus.COMPLETED
    all_ready=bool(decisions) and all(can_proceed(d) for d in decisions)
    held=sum(not can_proceed(d) for d in decisions)
    run=await service.repo.validation_hold_for_filing(parent.id)
    status=FTWAutomationStatus.COMPLETED if all_completed else FTWAutomationStatus.SAFE_TO_SEND if all_ready else FTWAutomationStatus.ACTION_NEEDED
    decision=FTWAutomationDecision(status=status,eligible=all_ready,
        reasons=[f'{len(decisions)-held} Schedule A groups can proceed independently; {held} groups need attention.'],
        next_action='VALIDATION_ONLY' if run else 'REVIEW_SOURCE_GROUPS' if held else None,
        policy_version=service.settings.ftw_automation_policy_version)
    # The parent has no combined update receipt. Never manufacture one from
    # its archived comparison when all children finish independently.
    await service.repo.update_filing(parent.id,{'automation_status':decision.status,
        'automation_reasons':decision.reasons,'automation_next_action':decision.next_action,
        'automation_policy_version':decision.policy_version,'automation_last_evaluated_at':decision.evaluated_at})
    await sync_group_overview(service.repo,parent.id)
    return decision


async def sync_group_overview(repo,parent_id):
    parent=await repo.get_filing(parent_id)
    if not parent or not parent.schedule_a_group_ids:return
    children=await repo.get_filings_by_ids(set(parent.schedule_a_group_ids))
    counters={k:sum(getattr(c,k) or 0 for c in children) for k in
        ('decision_required_count','blocked_field_count','will_update_count','kept_current_count','skipped_empty_count','unchanged_count')}
    counters['decision_required_count']+=len(set(parent.schedule_a_group_ids)-{c.id for c in children})
    await repo.update_filing(parent_id,counters)
