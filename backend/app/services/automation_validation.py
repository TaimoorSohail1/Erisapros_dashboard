"""Persistent evaluation-only runs. Suppression never expires or releases itself."""
import hashlib
import json
import xml.etree.ElementTree as ET
from uuid import uuid4

from app.models import AutomationValidationRun, AuditLog, FilingStatus, FTWAutomationStatus, FTWLocalAgentJobStatus
from app.repositories import get_repository
from app.services.ftwilliams_review import FTWilliamsReviewService


class ValidationWriteBlocked(ValueError):
    pass


def source_binding(filing):
    documents = filing.package_documents or [{"document_type": str(filing.document_type), "s3_key": filing.s3_key,
        "s3_bucket":filing.s3_bucket,"storage_path":filing.storage_path,"file_name":filing.file_name}]
    identity = [{k: d.get(k) for k in ("document_type", "file_name", "source_sha256", "s3_bucket", "s3_key", "storage_path")}
                for d in documents]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def review_targets(review):
    if not review:
        return []
    targets = []
    for family, customer, plan in [("ftw", review.ftw_customer_id, review.ftw_plan_id),
                                    ("external", review.customer_id, review.plan_id)]:
        if customer and plan and review.year:
            targets.append({"family": family, "customer_id": str(customer).strip(),
                            "plan_id": str(plan).strip(), "year": str(review.year).strip()})
    return targets


async def assert_filing_mutations_allowed(filing_id, repo=None):
    repo=repo or get_repository()
    run_id = await repo.validation_hold_for_filing(filing_id)
    if run_id:
        raise ValidationWriteBlocked(f"Validation run {run_id} is evaluation-only; approval and FT Williams writes are suppressed.")
    filing=await repo.get_filing(filing_id)
    if filing:
        if filing.schedule_a_group_ids or filing.schedule_a_grouping_state:
            raise ValueError('Choose an individual Schedule A group; the combined source package cannot be sent as one schedule.')
        from app.services.schedule_a_group_workflow import assert_group_current
        await assert_group_current(filing,repo)


async def assert_xml_mutations_allowed(request_xml, repo=None):
    root = ET.fromstring(request_xml)
    targets = []
    mutation = False
    unknown_target = False
    # Q / archive lookup / document generation are reads. Unknown transaction
    # types are treated as mutations, never as implicit permission to write.
    nodes = list(root.findall("./DataBatch/*")) + [n for n in root if n.tag not in {"KeyID", "DataBatch"}]
    for node in nodes:
        if node.tag == "GenerateDocument" or node.findtext("TransactionType") in {"Q", "GetData", "EINLookup"}:
            continue
        mutation = True
        found = False
        for family, customer_tag, plan_tag in [("ftw", "FTWCustomerID", "FTWPlanID"), ("external", "CustomerID", "PlanID")]:
            customer, plan, year = node.findtext(customer_tag), node.findtext(plan_tag), node.findtext("Year")
            if customer and plan and year:
                found = True
                targets.append({"family": family, "customer_id": customer.strip(), "plan_id": plan.strip(), "year": year.strip()})
        unknown_target = unknown_target or not found
    if mutation:
        run_id = await (repo or get_repository()).validation_hold_for_targets([] if unknown_target else targets)
        if run_id:
            raise ValidationWriteBlocked(f"Validation run {run_id} prohibits this FT Williams mutation.")


class AutomationValidationService:
    def __init__(self, repo=None):
        self.repo = repo or get_repository()

    async def create_run(self, run_id, filing_ids, *, created_by):
        ids = sorted(set(filing_ids))
        # Validate run identifiers before repository keys or dotted result paths.
        candidate = AutomationValidationRun(run_id=run_id, filing_ids=ids, created_by=created_by)
        existing = await self.repo.get_validation_run(run_id)
        if existing:
            if existing.filing_ids != ids:
                raise ValueError("An existing validation run cannot change its frozen filing scope.")
            if existing.state != "PREPARING":
                return existing
        lease_id = "validation-" + str(uuid4())
        acquired = []
        try:
            filings = []
            for fid in ids:
                filing = await self.repo.get_filing(fid)
                if not filing or filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
                    raise ValueError(f"Selected filing {fid} is unavailable.")
                if not await self.repo.try_acquire_automation_lease(fid, lease_id, 3600):
                    raise ValueError(f"Selected filing {fid} has an active automation operation. Wait for its outcome before validating.")
                acquired.append(fid)
                # Mongo lease acquisition advances updated_at. Capture the CAS
                # preimage from the primary AFTER that write, not a stale read.
                filing = await self.repo.get_validation_filing(fid)
                if not filing or filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
                    raise ValueError(f"Selected filing {fid} changed while reservation started.")
                jobs = await self.repo.list_ftw_local_agent_jobs_for_filing(fid)
                if any(job.status == FTWLocalAgentJobStatus.CLAIMED for job in jobs):
                    raise ValueError(f"Selected filing {fid} has a claimed browser operation. Wait for its outcome before validating.")
                other = await self.repo.validation_hold_for_filing(fid)
                if other and other != run_id:
                    raise ValueError(f"Selected filing {fid} belongs to another validation run.")
                filings.append(filing.model_copy(deep=True))
            if not existing:
                candidate.source_bindings = {str(f.id): source_binding(f) for f in filings}
                for filing in filings:
                    for target in review_targets(await self.repo.get_ftwilliams_review(filing.id)):
                        if target not in candidate.targets:
                            candidate.targets.append(target)
                # Persist target suppression before binding rows; even a partial
                # creation failure leaves a durable no-send guard in place.
                existing = await self.repo.create_validation_run(candidate)
                if existing.filing_ids != ids:
                    raise ValueError("Validation scope changed concurrently.")
            # A queue consumer can race scope creation. Suppression is now
            # durable; do not declare the run active until any prior claim has
            # reached a terminal outcome. Retrying this run cannot drop holds.
            for fid in ids:
                jobs = await self.repo.list_ftw_local_agent_jobs_for_filing(fid)
                if any(job.status == FTWLocalAgentJobStatus.CLAIMED for job in jobs):
                    raise ValueError("A browser operation was claimed during reservation. The run remains preparing and write-suppressed until its outcome is known.")
            for filing in filings:
                if source_binding(filing) != existing.source_bindings.get(str(filing.id)):
                    raise ValueError("Source package changed while validation scope was being reserved.")
                bound = await self.repo.bind_validation_filing(filing, run_id, lease_id)
                if not bound:
                    raise ValueError("A selected filing changed while validation was being reserved; its send hold remains active.")
            await self.repo.add_audit(AuditLog(event="AUTOMATION_VALIDATION_STARTED",
                message="Selected filings reserved for evaluation only; no FT Williams writes authorized.",
                details={"run_id": run_id, "filing_count": len(ids), "created_by": created_by}))
            return await self.repo.update_validation_run(run_id, {"state": "ACTIVE"})
        finally:
            for fid in acquired:
                await self.repo.release_automation_lease(fid, lease_id)

    async def evaluate(self, run_id, filing_id):
        run = await self.repo.get_validation_run(run_id)
        if not run or run.state == "PREPARING" or filing_id not in run.filing_ids or not run.suppress_writes:
            raise ValueError("An active evaluation-only validation run is required.")
        filing = await self.repo.get_filing(filing_id)
        if not filing or source_binding(filing) != run.source_bindings.get(filing_id):
            raise ValueError("Source package changed since capture; validation cannot reuse the stale baseline. The send hold remains active.")
        review = await self.repo.get_ftwilliams_review(filing_id)
        if review and filing.automation_status != FTWAutomationStatus.COMPLETED:
            review = await FTWilliamsReviewService().prepare_review(filing_id, send_queries=False)
        from app.services.ftwilliams_automation import FTWAutomationPolicy
        fields = await self.repo.list_fields(filing_id)
        filing = await self.repo.get_filing(filing_id) or filing
        if source_binding(filing) != run.source_bindings.get(filing_id):
            raise ValueError("Source package changed during evaluation; its send hold remains active.")
        decision = FTWAutomationPolicy().evaluate(filing, review, fields)
        group_results=[]
        if filing.schedule_a_group_ids:
            # The frozen scope still contains the original upload. Its
            # immutable page views are evaluated separately, never counted as
            # new client packages or combined into one FTW proposal.
            from app.services.schedule_a_group_workflow import assert_group_current
            for fid in filing.schedule_a_group_ids:
                child=await self.repo.get_filing(fid)
                if not child:raise ValueError('A source group is unavailable for validation.')
                await assert_group_current(child,self.repo)
                child_review=await self.repo.get_ftwilliams_review(fid)
                child_decision=FTWAutomationPolicy().evaluate(child,child_review,await self.repo.list_fields(fid))
                group_results.append({'filing_id':fid,'original_pages':child.schedule_a_source_group.pages,
                    'view_sha256':child.schedule_a_source_group.view_sha256,'decision':child_decision.model_dump(mode='json')})
            from app.services.ftwilliams_automation import FTWAutomationService
            decision=await FTWAutomationService(repo=self.repo).run(filing_id,review=review)
        result = {"filing_id": filing_id, "writes_suppressed": True, "source_binding": run.source_bindings[filing_id],
                  "decision": decision.model_dump(mode="json"), "review_available": review is not None}
        if group_results:result['schedule_a_groups']=group_results
        await self.repo.update_validation_run(run_id, {"results." + filing_id: result})
        # This updates operational labels only. The worker's validation branch
        # never calls approve_and_update, creates a copy job or queries FTW.
        from app.services.ftwilliams_automation import FTWAutomationService
        if not group_results:await FTWAutomationService(repo=self.repo).run(filing_id, review=review)
        return result
