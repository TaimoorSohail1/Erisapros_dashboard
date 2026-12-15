import asyncio
from copy import deepcopy
from datetime import datetime
from urllib.parse import urlsplit
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from app.auth import require_field_rule_admin
from app.config import get_settings
from app.models import (
    ApproveRequest,
    AuditLog,
    DocumentType,
    ExtractedFieldStatus,
    ExtractionJob,
    ExtractionJobStatus,
    FieldEditRequest,
    Filing,
    FilingDetail,
    FilingStatus,
    FormType,
    FTWFieldDecision,
    FTWilliamsComparisonField,
    FTWilliamsManualMatchRequest,
    FTWilliamsBringForwardReconcileRequest,
    FTWilliamsBrokerMatchesRequest,
    FTWilliamsScheduleABrokerRowsRequest,
    FTWilliamsPlanYearResolutionRequest,
    FTWilliamsPrepareReviewRequest,
    FTWilliamsReview,
    FTWilliamsScheduleAContractTypeRequest,
    FTWilliamsScheduleAMatchRequest,
    FTWilliamsSendUpdateRequest,
    RejectRequest,
    ReviewEvent,
)
from app.repositories import get_repository, retry_repository_read
from app.services.filing_pipeline import (
    build_safe_proposed_ftw_xml,
    harmonize_schedule_a_business_rule_fields,
    harmonize_schedule_a_reference_fields,
    process_package_extraction_job,
    form_type_for_document,
    remap_existing_fields_with_source_context,
    summarize_mapped_fields,
)
from app.services.field_rule_admin import FieldRuleService
from app.services.groundx_checkpoints import GroundXSubmissionUncertain, binding_key, job_checkpoint_journal, source_binding
from app.services.field_rules import is_retired_field
from app.services.ftwilliams_contract import (
    FTWPayloadValidationError,
    ftw_expected_format,
    normalize_ftw_update_value,
)
from app.services.ftwilliams_automation import (
    FTWAutomationPolicy,
    FTWAutomationService,
    automation_reset_values,
)
from app.services.ftwilliams_tags import resolve_ftw_update_tag
from app.services.error_normalizer import normalize_client_error
from app.services.schedule_a_classification import (
    apply_schedule_a_classification,
    classify_schedule_a_fields,
    filter_schedule_a_fields_for_contract_type,
)
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.ftwilliams_local_agent_jobs import FTWLocalAgentService
from app.services.storage import StorageService
from app.services.xml_builder import build_proposed_ftw_xml, update_values_for_form

router = APIRouter(prefix="/filings", tags=["filings"])


async def continue_ftw_automation(
    filing_id: str,
    review: FTWilliamsReview | None,
    *,
    propagate_failure: bool = False,
) -> FTWilliamsReview | None:
    """Continue the optional workflow after a reviewer resolves one exception."""
    settings = get_settings()
    if not settings.ftw_automation_enabled or review is None:
        return review
    from app.services.field_decisions import FieldDecisionService
    if await FieldDecisionService(get_repository()).pending(filing_id):
        if propagate_failure:
            raise ValueError('Another field choice is still being verified; automatic continuation will retry.')
        return review
    try:
        await FTWAutomationService(settings=settings).run(filing_id, review=review)
        return await get_repository().get_ftwilliams_review(filing_id) or review
    except Exception as exc:
        await get_repository().add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTW_AUTOMATION_FAILED",
                message="Automation stopped after a reviewer decision; the manual workflow remains available.",
                details={"error": str(exc)},
            )
        )
        if propagate_failure:
            raise
        return review


@router.get("")
async def list_filings():
    filings = [
        filing
        for filing in await retry_repository_read(lambda repo: repo.list_dashboard_filings())
        if filing.status not in {FilingStatus.SUPERSEDED, FilingStatus.DELETED}
    ]
    return {"filings": dedupe_active_sharefile_packages(filings)}


def dedupe_active_sharefile_packages(filings: list[Filing]) -> list[Filing]:
    latest_by_package: dict[str, Filing] = {}
    passthrough: list[Filing] = []
    for filing in filings:
        package_key = filing_package_key(filing)
        if not package_key:
            passthrough.append(filing)
            continue
        current = latest_by_package.get(package_key)
        if not current or (filing.updated_at, filing.created_at, filing.id or "") > (current.updated_at, current.created_at, current.id or ""):
            latest_by_package[package_key] = filing
    return sorted([*passthrough, *latest_by_package.values()], key=lambda item: item.created_at, reverse=True)


def filing_package_key(filing: Filing) -> str | None:
    for document in filing.package_documents:
        if document.get("package_key"):
            return str(document["package_key"])
    s3_key = str(filing.s3_key or "")
    if s3_key.startswith("sharefile-package/"):
        return s3_key.removeprefix("sharefile-package/")
    return None


def _stage_schedule_a_update(field: FTWilliamsComparisonField) -> FTWilliamsComparisonField:
    # Comparison is authoritative: valid single values are real WILL_UPDATE
    # proposals, while actual blocked conflicts belong in Decisions Needed.
    # Retain this adapter for old callers, but never create display-only sends.
    return field.model_copy(update={"staged_value": None}) if field.staged_value else field


def dashboard_filters(
    search: str = Query("", max_length=300), status: str = "ALL",
    contract: str = Query("ALL", pattern="^(ALL|UNKNOWN|NEEDS_REVIEW|EXPERIENCE_RATED|NONEXPERIENCE_RATED)$"),
    lifecycle: str = Query("ALL", pattern="^(ALL|ACTIVE|COMPLETED)$"), since: datetime | None = None,
):
    return dict(search=search, status=status, contract=contract, lifecycle=lifecycle, since=since)


@router.get("/dashboard")
async def get_dashboard_page(page: int = Query(1, ge=1), page_size: int = Query(25, ge=10, le=50),
                             filters: dict = Depends(dashboard_filters)):
    if page_size not in {10, 25, 50}:
        raise HTTPException(status_code=422, detail="Company page size must be 10, 25, or 50")
    return await retry_repository_read(lambda repo: repo.get_dashboard_page(page=page, page_size=page_size, **filters))


@router.get("/dashboard/company")
async def get_dashboard_company(company_key: str = Query(..., min_length=1, max_length=500),
                                filters: dict = Depends(dashboard_filters)):
    rows = await retry_repository_read(lambda repo: repo.get_dashboard_company(company_key, **filters))
    from app.services.filing_processing import attach_processing_summaries
    rows = await attach_processing_summaries(get_repository(),rows)
    return {"filings": rows}


@router.get("/{filing_id}", response_model=FilingDetail)
async def get_filing(filing_id: str):
    repo = get_repository()
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    if filing.schedule_a_parent_filing_id and not filing.automation_validation_run_id:
        filing=filing.model_copy(update={'automation_validation_run_id':await repo.validation_hold_for_filing(filing_id)})
    fields, events, jobs, audit_logs, ftw_review = await asyncio.gather(
        repo.list_fields(filing_id),
        repo.list_events(filing_id),
        repo.list_extraction_jobs(filing_id),
        repo.list_audit_logs(filing_id),
        repo.get_ftwilliams_review(filing_id),
    )
    fields = [field for field in fields if not is_retired_field(field)]
    groups=[]
    if filing.schedule_a_group_ids:
        from app.services.schedule_a_group_workflow import group_summaries
        groups=await group_summaries(repo,filing)
        # Preserve the archived parent comparison but never display it as a
        # current, combined Schedule A or overwrite per-group counts with it.
        ftw_review=None
        filing=filing.model_copy(update={'decision_required_count':sum(g.decision_required_count for g in groups)})
    if ftw_review:
        ftw_review = ftw_review.model_copy(
            deep=True,
            update={"fields": [_stage_schedule_a_update(field) for field in ftw_review.fields if not is_retired_field(field)]},
        )
        FTWilliamsReviewService()._mark_pending_broker_updates(ftw_review)
        ftw_review = FTWilliamsReviewService.with_literal_readback_results(ftw_review)
        counts = FTWilliamsReviewService._review_decision_count_updates(ftw_review)
        ftw_review = ftw_review.model_copy(update=counts)
        filing = filing.model_copy(update=counts)
    from app.services.filing_processing import processing_summary,attach_duplicate_history
    await attach_duplicate_history(repo,[filing])
    filing.processing_summary=processing_summary(filing,jobs,ftw_review)
    return FilingDetail(**filing.model_dump(), fields=fields, events=events, jobs=jobs, audit_logs=audit_logs, ftw_review=ftw_review,schedule_a_groups=groups)


@router.post('/{filing_id}/schedule-a-groups')
async def prepare_schedule_a_groups(filing_id: str):
    from app.services.schedule_a_group_workflow import create_schedule_a_groups
    repo=get_repository()
    if not await repo.get_filing(filing_id):raise HTTPException(status_code=404,detail='Filing not found')
    try:
        groups=await create_schedule_a_groups(repo,filing_id)
        if not groups:raise ValueError('Two independent source reads must identify separate completed Schedule As before grouping.')
        review=await FTWilliamsReviewService().prepare_review(filing_id,send_queries=False)
        await continue_ftw_automation(filing_id,review)
    except ValueError as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    return await get_filing(filing_id)


@router.delete("/{filing_id}")
async def delete_filing_from_dashboard(filing_id: str):
    repo = get_repository()
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")

    primary_item_id = str(filing.sharefile_item_id or "")
    source_items: dict[str, str] = {}
    if filing.import_identity_key:
        from app.services.atomic_records import AtomicRecords
        owner = await AtomicRecords(repo, 'filing_import_identities').get(filing.import_identity_key)
        if owner and owner.get('filing_id') == filing.id:
            for alias in owner.get('aliases', []):
                if alias.get('item_id'):
                    source_items[str(alias['item_id'])] = filing.file_name
    if primary_item_id:
        source_items[primary_item_id] = filing.file_name
    for document in filing.package_documents:
        item_id = str(document.get("sharefile_item_id") or "")
        document_type = document.get("document_type")
        if isinstance(document_type, DocumentType):
            document_type = document_type.value
        # A Plan Worksheet is shared by every Schedule A in the same client/year.
        # Deleting one filing must not suppress that shared companion document.
        if not item_id or (document_type == DocumentType.PLAN_WORKSHEET.value and item_id != primary_item_id):
            continue
        source_items[item_id] = str(document.get("file_name") or filing.file_name)
    for item_id, file_name in source_items.items():
        await repo.upsert_sharefile_suppression(
            item_id,
            {
                "filing_id": filing_id,
                "file_name": file_name,
                "reason": "DASHBOARD_DELETE",
            },
        )

    updated = await repo.update_filing(
        filing_id,
        {
            "status": FilingStatus.DELETED,
            "error_message": None,
        },
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Filing not found")

    from app.services.dashboard import invalidate_dashboard_snapshot
    invalidate_dashboard_snapshot(repo)
    cancelled_ftw_job_ids = await FTWLocalAgentService(
        repo=repo
    ).cancel_undispatched_jobs_for_filing(filing_id)

    await repo.add_event(ReviewEvent(filing_id=filing_id, type="DELETE_FROM_DASHBOARD"))
    await repo.add_audit(
        AuditLog(
            filing_id=filing_id,
            event="DASHBOARD_DELETE",
            message="Filing removed from ERISAPros dashboard.",
            details={
                "file_name": filing.file_name,
                "intake_source": filing.intake_source,
                "sharefile_item_id": filing.sharefile_item_id,
                "sharefile_parent_id": filing.sharefile_parent_id,
                "cancelled_ftw_job_ids": cancelled_ftw_job_ids,
            },
        )
    )
    return {"status": updated.status}


@router.post("/{filing_id}/retry-extraction")
async def retry_extraction(filing_id: str, background_tasks: BackgroundTasks):
    from app.services.import_outbox import run_owned_extraction
    result={}
    repo = get_repository()
    async def submit():
        result['response']=await _retry_extraction_locked(filing_id,background_tasks,repo)
    if not await run_owned_extraction(repo,'retry-request:'+filing_id,submit):
        raise HTTPException(409,'A retry request is already being submitted. Refresh this filing.')
    return result['response']


async def _retry_extraction_locked(filing_id,background_tasks,repo):
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    if filing.schedule_a_grouping_state:
        raise HTTPException(status_code=409,detail='Open the individual Schedule A before changing its extraction. The original packet is preserved.')
    if filing.status in {FilingStatus.DELETED,FilingStatus.SUPERSEDED}:
        raise HTTPException(409,'This filing is no longer active.')
    review=await repo.get_ftwilliams_review(filing_id)
    from app.services.field_decisions import FieldDecisionService
    if (filing.import_reprocessing_job_id or await FieldDecisionService(repo).pending(filing_id)
            or (filing.automation_lease_expires_at and filing.automation_lease_expires_at>datetime.utcnow())
            or (review and review.status=='UPDATE_UNKNOWN')):
        raise HTTPException(409,'An extraction, decision or FT Williams operation is pending. Verify it before retrying.')
    jobs = await repo.list_extraction_jobs(filing_id)
    latest = max(jobs, key=lambda item: item.created_at) if jobs else None
    if latest and latest.status in {
        ExtractionJobStatus.QUEUED, ExtractionJobStatus.SENT_TO_GROUNDX,
        ExtractionJobStatus.EXTRACTING, ExtractionJobStatus.RAW_EXTRACTION_SAVED,
        ExtractionJobStatus.MAPPING,
    }:
        raise HTTPException(status_code=409, detail="An extraction job is already active. Verify its worker and provider process before retrying.")
    try:
        stored_documents = filing.package_documents or [
            {
                "file_name": filing.file_name,
                "document_type": filing.document_type,
                "s3_key": filing.s3_key,
                "s3_bucket": filing.s3_bucket,
                "storage_path": filing.storage_path,
            }
        ]
        documents = []
        storage_service = StorageService()
        for document in stored_documents:
            documents.append(
                {
                    "file_name": document["file_name"],
                    "document_type": DocumentType(document.get("document_type") or DocumentType.SCHEDULE_A.value),
                    "file_bytes": storage_service.load_pdf(document["s3_key"], document.get("s3_bucket"), document.get("storage_path")),
                }
            )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if latest and latest.status == ExtractionJobStatus.FAILED and latest.attempts:
        snapshot = await FieldRuleService(repo).published_snapshot()
        try:
            checkpoints, _ = await job_checkpoint_journal(repo, filing.id, latest.id, snapshot.version)
        except GroundXSubmissionUncertain as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        current_bindings = {binding_key(source_binding(document['file_bytes'], document['file_name'],
            form_type_for_document(document['document_type']), get_settings().groundx_bucket_id)) for document in documents}
        if (not checkpoints or not set(checkpoints) <= current_bindings
                or any(not entry.get('process_id') for entry in checkpoints.values())):
            raise HTTPException(status_code=409, detail="The prior provider submission is unverified or its source changed. Verify the existing process before retrying; no new upload was queued.")
        job = latest
        await repo.update_extraction_job(job.id, {'status': ExtractionJobStatus.QUEUED,
            'last_error': None, 'next_retry_at': None})
    else:
        job = await repo.create_extraction_job(ExtractionJob(filing_id=filing.id))
    requested_at=datetime.utcnow()
    outbox=None
    if get_settings().sharefile_content_dedup_enabled:
        from app.services.atomic_records import AtomicRecords
        import hashlib
        references=[]
        for stored,document in zip(stored_documents,documents):
            references.append({**{k:stored.get(k) for k in ['file_name','source_file_name','s3_key','s3_bucket','storage_path','sharefile_item_id','sharefile_path']},
                'document_type':document['document_type'].value,'source_sha256':hashlib.sha256(document['file_bytes']).hexdigest()})
        outbox=AtomicRecords(repo,'filing_import_outbox')
        pending={'filing_id':filing.id,'documents':references,'state':'PENDING','created_at':requested_at,'rescan':True,'explicit_retry':True}
    await repo.update_filing(filing.id, {"status": FilingStatus.QUEUED, "error_message": None,
        'last_retry_requested_at':requested_at,'retry_job_id':job.id,
        **({'import_reprocessing_job_id':job.id+':queued'} if outbox is not None else {}),
        'automation_status':'PROCESSING' if get_settings().ftw_automation_enabled else filing.automation_status,
        'automation_reasons':['Reprocessing queued from the stored source.']})
    if outbox is not None:
        previous=await outbox.insert(job.id,pending)
        if previous.get('state')=='FAILED':await outbox.update(job.id,pending,{'state':'FAILED'})
    await repo.add_audit(AuditLog(filing_id=filing.id, event="RETRY_QUEUED", message="Extraction retry queued from stored package."))
    if not get_settings().sharefile_content_dedup_enabled:
        background_tasks.add_task(process_package_extraction_job, filing.id, job.id, documents)
    return {"id": filing.id, "status": FilingStatus.QUEUED, "job_id": job.id}


@router.post("/{filing_id}/re-evaluate-rules")
async def re_evaluate_filing_rules(
    filing_id: str,
    claims: dict = Depends(require_field_rule_admin),
):
    repo = get_repository()
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    if filing.schedule_a_grouping_state:
        raise HTTPException(status_code=409,detail='Re-evaluate the individual Schedule A. Its original parent fields are preserved.')
    existing_fields = await repo.list_fields(filing_id)
    snapshot = await FieldRuleService(repo).published_snapshot()
    fields = remap_existing_fields_with_source_context(filing_id, existing_fields, snapshot.rules)
    fields = harmonize_schedule_a_reference_fields(fields)
    fields = harmonize_schedule_a_business_rule_fields(fields)
    classification = apply_schedule_a_classification(fields, filing.schedule_a_classification_signals)
    relevant_fields = filter_schedule_a_fields_for_contract_type(fields, classification.contract_type, rules=snapshot.rules)
    summary = summarize_mapped_fields(relevant_fields)
    saved_fields = await repo.replace_fields(filing_id, fields)
    proposed_xml = build_proposed_ftw_xml(
        filter_schedule_a_fields_for_contract_type(saved_fields, classification.contract_type, rules=snapshot.rules)
    )
    await repo.update_filing(
        filing_id,
        {
            "status": summary["status"],
            "field_rule_set_version": snapshot.version,
            "overall_confidence": summary["overall_confidence"],
            "missing_high_priority_count": summary["missing_high_priority_count"],
            "missing_medium_priority_count": summary["missing_medium_priority_count"],
            "missing_low_priority_count": summary["missing_low_priority_count"],
            "low_confidence_count": summary["low_confidence_count"],
            "unmapped_count": summary["unmapped_count"],
            "review_field_count": summary["review_field_count"],
            "found_field_count": summary["found_field_count"],
            "excluded_field_count": max(0, len(fields) - len(relevant_fields)),
            "schedule_a_contract_type": classification.contract_type,
            "schedule_a_contract_type_reason": classification.reason,
            "schedule_a_contract_type_confirmed": True,
            "schedule_a_contract_type_confidence": classification.confidence,
            "schedule_a_contract_type_evidence": list(classification.evidence),
            "proposed_xml": proposed_xml,
        },
    )
    # The filing detail page merges stored extraction fields with the cached
    # FT Williams comparison. Rebuild that comparison from the newly mapped
    # fields so removed/renamed rules cannot remain as stale decision rows.
    await FTWilliamsReviewService().prepare_review(filing_id, send_queries=False)
    await repo.add_audit(
        AuditLog(
            filing_id=filing_id,
            event="FIELD_RULES_RE_EVALUATED",
            message="Stored extraction values were re-evaluated using the latest published field rules.",
            details={
                "field_rule_set_version": snapshot.version,
                "actor": claims.get("email") or claims.get("sub"),
                "eyelevel_rerun": False,
                "schedule_a_contract_type": classification.contract_type,
                "schedule_a_contract_type_reason": classification.reason,
                "schedule_a_contract_type_confidence": classification.confidence,
                "schedule_a_contract_type_evidence": list(classification.evidence),
            },
        )
    )
    return {
        "status": "re-evaluated",
        "field_rule_set_version": snapshot.version,
        "field_count": len(relevant_fields),
    }


@router.patch("/{filing_id}/fields/{field_id}")
async def update_field(filing_id: str, field_id: str, payload: FieldEditRequest, request: Request = None):
    repo = get_repository()
    if request and 'respond-async' in getattr(request,'headers',{}).get('prefer','').lower():
        if not get_settings().field_decision_async_enabled:
            raise HTTPException(503, 'Decision saving is temporarily paused. Please retry shortly.', headers={'Retry-After': '2'})
        from fastapi.responses import JSONResponse
        from app.services.field_decisions import FieldDecisionService
        claims=getattr(request.state,'user',{})
        actor={k:claims[k] for k in ('sub','email') if k in claims}
        return JSONResponse(await FieldDecisionService(repo).submit(filing_id,field_id,payload,actor),status_code=202)
    filing = await repo.get_filing(filing_id)
    if not filing or filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
        raise HTTPException(status_code=404, detail="Filing not found")
    if filing.schedule_a_grouping_state:
        raise HTTPException(status_code=409,detail='Choose the individual Schedule A before editing its fields.')
    if filing.import_reprocessing_job_id:
        raise HTTPException(status_code=409,detail='This filing is being refreshed. Retry the choice after processing finishes.')
    if filing.schedule_a_parent_filing_id:
        from app.services.schedule_a_group_workflow import assert_group_current
        try:await assert_group_current(filing,repo)
        except ValueError as exc:raise HTTPException(status_code=409,detail=str(exc)) from exc
    existing_fields, published_rules, existing_review = await asyncio.gather(
        repo.list_fields(filing_id),
        FieldRuleService(repo).published_rules(),
        repo.get_ftwilliams_review(filing_id),
    )
    existing_field = next((item for item in existing_fields if item.id == field_id), None)
    if not existing_field:
        raise HTTPException(status_code=404, detail="Field not found")
    from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
    shared_choices = SharedWorksheetDecisions(repo)
    shared_snapshot = shared_choices.capture(filing,existing_field,existing_review,payload)
    from app.services.decision_context import active_decision
    operation=active_decision.get()
    if existing_field.pending_decision_id and (not operation or operation['operation_id']!=existing_field.pending_decision_id):
        raise HTTPException(409,'A choice for this field is still pending verification.')
    if payload.decision == "KEEP_CURRENT":
        if payload.mark_missing or not existing_review:
            raise HTTPException(status_code=422, detail="Keep Current requires a current FT Williams comparison.")
        service = FTWilliamsReviewService()
        old_target = (existing_review.ftw_customer_id, existing_review.ftw_plan_id,
                      existing_review.year, existing_review.ftw_seq_no)
        fresh = await service.prepare_review(filing_id, send_queries=True,
            reuse_current_snapshot=False, apply_automatic_derivations=False)
        target = (fresh.ftw_customer_id, fresh.ftw_plan_id, fresh.year, fresh.ftw_seq_no)
        comparison = next((c for c in fresh.fields if c.field_id == field_id), None)
        if (not fresh.current_query_success or fresh.current_query_complete is not True
                or not all(target[:3]) or comparison is None or not comparison.current_value.strip()):
            raise HTTPException(status_code=409, detail="A complete fresh vendor comparison is required. Refresh FTW data.")
        if old_target != target or payload.proposed_value != comparison.current_value:
            raise HTTPException(status_code=409, detail="FT Williams target or current value changed. Review the fresh comparison before keeping it.")
        shared_snapshot = shared_choices.capture(filing,existing_field,fresh,payload)
        latest_filing = await repo.get_filing(filing_id)
        if not latest_filing or latest_filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
            raise HTTPException(status_code=409, detail="This filing is no longer active; the choice was not applied.")
        if latest_filing.import_reprocessing_job_id:
            raise HTTPException(status_code=409, detail="This filing is being refreshed. Retry the choice after processing finishes.")
        latest_fields = await repo.list_fields(filing_id)
        latest = next((f for f in latest_fields if f.id == field_id), None)
        if latest is None:
            raise HTTPException(status_code=409, detail="Source field changed. Refresh the filing review.")
        context = service.current_preservation_context(latest_filing, latest, fresh, comparison.current_value)
        shared_snapshot = await shared_choices.checkpoint(shared_snapshot,operation)
        field = await repo.update_field(filing_id, field_id, latest.proposed_value,
            status=latest.status, status_reason=latest.status_reason, keep_current_context=context)
        latest_fields = [field if f.id == field_id else f for f in latest_fields]
        service._apply_preserved_current_decisions(latest_filing, latest_fields, fresh)
        counts = service._review_decision_count_updates(fresh)
        fresh = await repo.upsert_ftwilliams_review(fresh.model_copy(update=counts))
        # Rebuild the preview from the same fresh vendor snapshot after saving
        # the no-write decision. Do not leave a kept replacement in displayed
        # XML or query the vendor a second time for this reviewer command.
        fresh = await service.prepare_review(filing_id, send_queries=False,
            apply_automatic_derivations=False,
            preloaded=(latest_filing, latest_fields, published_rules, fresh))
        saved_filing = await repo.update_active_filing(filing_id, {**counts, **automation_reset_values(get_settings(),
            "A reviewer kept the current vendor value; re-evaluate the remaining changes.")})
        if not saved_filing:
            raise HTTPException(status_code=409, detail="This filing is no longer active; no update was sent.")
        claims = getattr(request.state, "user", {}) if request else {}
        await repo.add_event(ReviewEvent(filing_id=filing_id, type="KEEP_CURRENT", field_id=field_id,
            before=comparison.current_value, after=comparison.current_value,
            reason="Retain existing vendor value without selecting an outbound replacement."))
        await repo.add_audit(AuditLog(filing_id=filing_id, event="FTWILLIAMS_KEEP_CURRENT",
            message="Reviewer preserved a fresh current FT Williams value without editing source data.",
            details={"field_id": field_id, "target": target, "context_sha256": context,
                     "actor": claims.get("email") or claims.get("sub"), "vendor_write": False}))
        if not (request and getattr(request.state,'defer_decision_automation',False)):
            await shared_choices.publish(shared_snapshot)
            fresh = await continue_ftw_automation(filing_id, fresh)
        elif request:
            request.state.shared_decision_snapshot = shared_snapshot
        latest_filing = await repo.get_filing(filing_id)
        return {"field": field, "proposed_xml": latest_filing.proposed_xml or "", "ftw_review": fresh}
    proposed_value = "" if payload.mark_missing else payload.proposed_value
    update_tag = resolve_ftw_update_tag(existing_field)
    if not payload.mark_missing and update_tag:
        try:
            preview_field = existing_field.model_copy(
                update={"proposed_value": proposed_value, "status": ExtractedFieldStatus.EDITED}
            )
            # Validate the exact outbound components. Some UI fields (such as
            # sponsor address and indicator groups) expand into multiple FTW tags.
            update_values_for_form([preview_field], existing_field.form_type)
            if existing_field.mapped_rule_key not in {
                "form_5500_part_i_1f_plan_sponsor_address",
                "form_5500_part_ii_9_plan_funding_arrangement",
                "form_5500_part_ii_10a_plan_benefit_arrangement",
            }:
                proposed_value = normalize_ftw_update_value(
                    existing_field.form_type,
                    update_tag,
                    proposed_value,
                )
        except FTWPayloadValidationError as exc:
            issue = exc.issues[0]
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "FTW_FIELD_VALIDATION_FAILED",
                    "field_id": field_id,
                    "tag": issue.tag,
                    "message": issue.reason,
                    "expected_format": ftw_expected_format(issue.tag),
                    "value": issue.value,
                },
            ) from exc
    before = next((field.proposed_value for field in existing_fields if field.id == field_id), None)
    current_filing = await repo.get_filing(filing_id)
    if not current_filing or current_filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
        raise HTTPException(status_code=409, detail="This filing is no longer active; the choice was not applied.")
    if current_filing.import_reprocessing_job_id:
        raise HTTPException(status_code=409, detail="This filing is being refreshed. Retry the choice after processing finishes.")
    field_status = ExtractedFieldStatus.MISSING if payload.mark_missing else ExtractedFieldStatus.EDITED
    status_reason = "Marked missing by reviewer." if payload.mark_missing else "Value confirmed by reviewer."
    shared_snapshot = await shared_choices.checkpoint(shared_snapshot,operation)
    field = await repo.update_field(
        filing_id,
        field_id,
        proposed_value,
        status=field_status,
        status_reason=status_reason,
    )
    if not field:
        raise HTTPException(status_code=404, detail="Field not found")
    fields = [field if item.id == field_id else item for item in existing_fields]
    computed_classification = classify_schedule_a_fields(fields, filing.schedule_a_classification_signals)
    contract_type = (
        filing.schedule_a_contract_type
        if filing.schedule_a_contract_type.value not in {"UNKNOWN", "NEEDS_REVIEW"}
        else computed_classification.contract_type
    )
    relevant_fields = filter_schedule_a_fields_for_contract_type(
        fields,
        contract_type,
        rules=published_rules,
    )
    # Field decisions are isolated commands. Preview validation may inspect the
    # whole proposed payload, but it must never mutate or persist another row.
    preview_fields = [deepcopy(item) for item in relevant_fields]
    proposed_xml, _preview_validation_issues = build_safe_proposed_ftw_xml(preview_fields)
    preview_field = next((item for item in preview_fields if item.id == field_id), None)
    if preview_field and preview_field.status != field.status:
        field = await repo.update_field(
            filing_id,
            field_id,
            preview_field.proposed_value,
            status=preview_field.status,
            status_reason=preview_field.status_reason,
        )
        fields = [field if item.id == field_id else item for item in fields]
        relevant_fields = filter_schedule_a_fields_for_contract_type(
            fields,
            contract_type,
            rules=published_rules,
        )
    summary = summarize_mapped_fields(relevant_fields)
    saved_filing = await repo.update_active_filing(
        filing_id,
        {
            "status": summary["status"],
            "approved_at": None,
            "error_message": None,
            "proposed_xml": proposed_xml,
            "overall_confidence": summary["overall_confidence"],
            "missing_high_priority_count": summary["missing_high_priority_count"],
            "missing_medium_priority_count": summary["missing_medium_priority_count"],
            "missing_low_priority_count": summary["missing_low_priority_count"],
            "low_confidence_count": summary["low_confidence_count"],
            "unmapped_count": summary["unmapped_count"],
            "review_field_count": summary["review_field_count"],
            "found_field_count": summary["found_field_count"],
            "excluded_field_count": max(0, len(fields) - len(relevant_fields)),
            **automation_reset_values(
                get_settings(),
                "A reviewer changed an extracted value; automation requires a fresh FT Williams comparison.",
            ),
        },
    )
    if not saved_filing:
        await repo.add_audit(AuditLog(filing_id=filing_id, event='INACTIVE_FIELD_CHOICE_STOPPED',
            message='The filing became inactive while a choice was being saved; it was not restored and no update was sent.',
            details={'field_id': field_id, 'before': before, 'requested': proposed_value}))
        raise HTTPException(status_code=409, detail="This filing is no longer active; no update was sent.")
    field = next((item for item in fields if item.id == field_id), field)
    ftw_review = None
    try:
        ftw_review = await FTWilliamsReviewService().prepare_review(
            filing_id,
            send_queries=False,
            apply_automatic_derivations=False,
            preloaded=(filing, fields, published_rules, existing_review),
        )
    except ValueError:
        pass
    if not (request and getattr(request.state,'defer_decision_automation',False)):
        await shared_choices.publish(shared_snapshot)
        ftw_review = await continue_ftw_automation(filing_id, ftw_review)
    elif request:
        request.state.shared_decision_snapshot = shared_snapshot
    await repo.add_event(
        ReviewEvent(
            filing_id=filing_id,
            type="MARK_MISSING" if payload.mark_missing else "EDIT",
            field_id=field_id,
            before=before,
            after=proposed_value,
        )
    )
    return {"field": field, "proposed_xml": proposed_xml, "ftw_review": ftw_review}


@router.get('/{filing_id}/field-decisions/{operation_id}')
async def field_decision_status(filing_id: str, operation_id: str):
    from app.services.field_decisions import FieldDecisionService
    return await FieldDecisionService(get_repository()).status(filing_id,operation_id)


@router.post("/{filing_id}/approve")
async def approve_filing(filing_id: str, payload: ApproveRequest):
    raise HTTPException(status_code=410, detail="Filing approval has been removed. Use Send to FT Williams to send selected changes.")


@router.post("/{filing_id}/unapprove")
async def unapprove_filing(filing_id: str):
    raise HTTPException(status_code=410, detail="Filing approval has been removed. Historical approval records are unchanged.")


@router.post("/{filing_id}/reject")
async def reject_filing(filing_id: str, payload: RejectRequest):
    repo = get_repository()
    filing = await repo.update_filing(
        filing_id,
        {
            "status": FilingStatus.REJECTED,
            "rejected_at": datetime.utcnow(),
            "rejection_reason": payload.reason,
            "error_message": None,
        },
    )
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    await repo.add_event(ReviewEvent(filing_id=filing_id, type="REJECT", reason=payload.reason))
    await repo.add_audit(AuditLog(filing_id=filing_id, event="REJECTED", message="Reviewer rejected filing.", details={"reason": payload.reason}))
    return {"status": FilingStatus.REJECTED}


@router.post("/{filing_id}/regenerate-xml")
async def regenerate_xml(filing_id: str):
    repo = get_repository()
    if not await repo.get_filing(filing_id):
        raise HTTPException(status_code=404, detail="Filing not found")
    fields = await repo.list_fields(filing_id)
    try:
        proposed_xml = build_proposed_ftw_xml(fields)
    except FTWPayloadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"proposed_xml": proposed_xml}


@router.post("/{filing_id}/ftw/prepare")
async def prepare_ftwilliams_review(filing_id: str, payload: FTWilliamsPrepareReviewRequest):
    repo = get_repository()
    if not await repo.get_filing(filing_id):
        raise HTTPException(status_code=404, detail="Filing not found")
    try:
        review = await FTWilliamsReviewService().prepare_review(filing_id, send_queries=payload.send_queries)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/bring-forward-link")
async def get_ftwilliams_bring_forward_link(filing_id: str):
    repo = get_repository()
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    review = await repo.get_ftwilliams_review(filing_id)
    if not review or not review.bring_forward_required:
        raise HTTPException(status_code=409, detail="FT Williams Bring Forward is not required for this filing.")
    url = FTWilliamsReviewService().plan_page_url_for_review(review)
    plan_specific = bool(url)
    if not url:
        # Preserve the established manual workflow for legacy/unmapped plans.
        # Automatic Bring Forward still fails closed in the browser agent unless
        # the separate plan-specific browser mapping has been confirmed.
        url = "https://www.ftwilliam.com/cgi-bin/index.cgi?#go=home"
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        safe_url = (
            parsed.scheme == "https"
            and (host == "ftwilliam.com" or host.endswith(".ftwilliam.com"))
            and not parsed.username
            and not parsed.password
            and parsed.port in {None, 443}
        )
    except ValueError:
        safe_url = False
    if not safe_url:
        raise HTTPException(status_code=400, detail="A safe plan-specific FT Williams URL is not configured.")
    await repo.add_audit(
        AuditLog(
            filing_id=filing_id,
            event="FTWILLIAMS_BRING_FORWARD_OPENED",
            message="Reviewer opened FT Williams to complete the native Bring Forward action.",
            details={
                "target_year": review.year,
                "prior_year": review.comparison_year,
                "mutation_requested": False,
                "plan_specific": plan_specific,
            },
        )
    )
    return {
        "url": url,
        "target_year": review.year,
        "prior_year": review.comparison_year,
        "plan_specific": plan_specific,
    }


@router.post("/{filing_id}/ftw/confirm-bring-forward")
async def confirm_ftwilliams_bring_forward(filing_id: str):
    """Record an explicit, target-bound approval before browser automation."""
    repo = get_repository()
    filing = await repo.get_filing(filing_id)
    if not filing:
        raise HTTPException(status_code=404, detail="Filing not found")
    review = await repo.get_ftwilliams_review(filing_id)
    if not review or not (review.bring_forward_required or not review.current_year_exists):
        raise HTTPException(status_code=409, detail="FT Williams Bring Forward is not required for this filing.")

    settings = get_settings()
    if not settings.ftw_automation_enabled or not settings.ftw_automation_bring_forward_enabled:
        raise HTTPException(status_code=409, detail="Automatic Bring Forward is disabled.")
    if (
        not str(review.ftw_customer_id or "").strip()
        or not str(review.ftw_plan_id or "").strip()
        or not str(review.ftw_browser_customer_id or "").strip()
        or not str(review.ftw_browser_plan_id or "").strip()
    ):
        raise HTTPException(status_code=409, detail="The FT Williams lookup did not return a complete client and browser plan identity.")

    policy = FTWAutomationPolicy(settings)
    target_error = policy._test_target_error(review)
    if target_error:
        raise HTTPException(status_code=403, detail=target_error)

    target_key = policy.bring_forward_target_key(review)
    approved_at = datetime.utcnow()
    await repo.update_filing(
        filing_id,
        {
            "automation_bring_forward_approved_target_key": target_key,
            "automation_bring_forward_approved_at": approved_at,
        },
    )
    await repo.add_audit(
        AuditLog(
            filing_id=filing_id,
            event="FTW_AUTOMATION_BRING_FORWARD_APPROVED",
            message="Reviewer confirmed the exact demo plan and year for Bring Forward.",
            details={
                "target_year": review.year,
                "plan_name": review.plan_lookup.plan_name if review.plan_lookup else None,
                "plan_number": filing.dashboard_plan_number,
                "approved_at": approved_at.isoformat(),
            },
        )
    )
    decision = await FTWAutomationService(repo=repo, settings=settings).run(
        filing_id,
        review=review,
    )
    return {
        "ftw_review": await repo.get_ftwilliams_review(filing_id) or review,
        "automation_status": decision.status,
        "automation_next_action": decision.next_action,
    }


@router.post("/{filing_id}/ftw/reconcile-bring-forward")
async def reconcile_ftwilliams_bring_forward(
    filing_id: str,
    payload: FTWilliamsBringForwardReconcileRequest,
    _claims: dict = Depends(require_field_rule_admin),
):
    """Explicitly resolve a stale/uncertain Bring Forward attempt."""
    try:
        return await FTWLocalAgentService().reconcile_bring_forward(
            filing_id,
            payload.resolution,
            payload.reason,
        )
    except ValueError as exc:
        message = str(exc)
        status_code = 404 if message == "Filing not found" else 409
        raise HTTPException(status_code=status_code, detail=message) from exc


@router.post("/{filing_id}/ftw/manual-match")
async def apply_manual_ftwilliams_match(filing_id: str, payload: FTWilliamsManualMatchRequest):
    try:
        review = await FTWilliamsReviewService().apply_manual_plan_match(filing_id, payload)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/schedule-a-match")
async def select_ftwilliams_schedule_a_match(filing_id: str, payload: FTWilliamsScheduleAMatchRequest):
    try:
        review = await FTWilliamsReviewService().select_schedule_a_match(filing_id, payload)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/plan-year-resolution")
async def resolve_ftwilliams_plan_year_conflict(
    filing_id: str,
    payload: FTWilliamsPlanYearResolutionRequest,
):
    try:
        review = await FTWilliamsReviewService().resolve_plan_year_conflict(filing_id, payload.resolution)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/schedule-a-broker-matches")
async def set_ftwilliams_schedule_a_broker_matches(filing_id: str, payload: FTWilliamsBrokerMatchesRequest):
    try:
        review = await FTWilliamsReviewService().set_schedule_a_broker_matches(filing_id, payload)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/broker-review-context")
async def load_ftwilliams_broker_review_context(filing_id: str):
    """Opening/cancelling a broker review must never invoke automatic sending."""
    try:
        review = await FTWilliamsReviewService().prepare_review(filing_id, send_queries=True)
    except ValueError as exc:
        raise HTTPException(status_code=404 if str(exc) == 'Filing not found' else 400, detail=str(exc)) from exc
    return {'ftw_review': review}


@router.put("/{filing_id}/ftw/schedule-a-broker-rows")
async def update_ftwilliams_schedule_a_broker_rows(
    filing_id: str,
    payload: FTWilliamsScheduleABrokerRowsRequest,
    request: Request,
):
    try:
        claims = getattr(request.state, 'user', None) or {}
        actor = str(claims.get('sub') or ("local-reviewer" if not get_settings().auth_enabled else ""))
        review = await FTWilliamsReviewService().update_schedule_a_broker_rows(filing_id, payload, actor=actor)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 409 if 'changed' in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    if payload.action == 'identity_reviewed':
        # Saving a grouping decision is not approval of the final roster.
        return {"ftw_review": review}
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/schedule-a-contract-type")
async def set_ftwilliams_schedule_a_contract_type(filing_id: str, payload: FTWilliamsScheduleAContractTypeRequest):
    try:
        review = await FTWilliamsReviewService().set_schedule_a_contract_type(filing_id, payload)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"ftw_review": await continue_ftw_automation(filing_id, review)}


@router.post("/{filing_id}/ftw/send-update")
async def send_approved_ftwilliams_update(filing_id: str, payload: FTWilliamsSendUpdateRequest, request: Request = None):
    if request and 'respond-async' in request.headers.get('prefer','').lower():
        from fastapi.responses import JSONResponse
        from app.services.ftw_send_operations import FTWSendOperations
        claims = getattr(request.state,'user',{})
        actor = {k:claims[k] for k in ('sub','email') if k in claims}
        return JSONResponse(await FTWSendOperations(get_repository()).submit(filing_id,payload,actor),status_code=202)
    try:
        review = await FTWilliamsReviewService().send_approved_update(filing_id, payload)
    except ValueError as exc:
        status_code = 404 if str(exc) == "Filing not found" else 400
        saved_review = await get_repository().get_ftwilliams_review(filing_id)
        client_error = (
            saved_review.active_failure_client_error
            if saved_review and saved_review.active_failure_client_error
            else saved_review.client_error
            if saved_review and saved_review.client_error
            else normalize_client_error(str(exc))
        )
        detail = client_error.model_dump(mode="json") if client_error else str(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc
    # Manual selection must not trigger a second automatic write of unselected fields.
    # Scheduled automation and its existing opt-in policy are independent.
    return {"ftw_review": review}


@router.get('/{filing_id}/ftw/send-operations/{operation_id}')
async def ftw_send_operation_status(filing_id: str, operation_id: str):
    from app.services.ftw_send_operations import FTWSendOperations
    return await FTWSendOperations(get_repository()).status(filing_id,operation_id)


@router.get("/{filing_id}/ftw/audit-pdf")
async def download_ftwilliams_audit_pdf(filing_id: str):
    review = await get_repository().get_ftwilliams_review(filing_id)
    if not review:
        raise HTTPException(status_code=404, detail="FT Williams review not found")
    if review.audit_pdf_status != "AVAILABLE" or not review.audit_pdf_key:
        raise HTTPException(status_code=404, detail="Verified FT Williams Schedule A PDF is not available")
    try:
        pdf = StorageService().load_pdf(
            review.audit_pdf_key,
            review.audit_pdf_bucket,
            review.audit_pdf_local_path,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="ftw-schedule-a-{review.year or "current"}.pdf"'},
    )
