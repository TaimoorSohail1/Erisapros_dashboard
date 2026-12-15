import asyncio
import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from collections.abc import Awaitable, Callable
from typing import TypeVar
from uuid import uuid4
from bson import ObjectId
from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_preferences import ReadPreference
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
from app.config import get_settings
from app.services.ftwilliams_failures import classify_ftwilliams_failure, failure_reason
from app.models import (
    AutomationValidationRun,
    AuditLog,
    ExtractedField,
    ExtractedFieldStatus,
    ExtractionJob,
    FTWilliamsReview,
    FTWilliamsFailureType,
    FTWilliamsSchemaSnapshot,
    FTWilliamsPlanMapping,
    FTWLocalAgentDevice,
    FTWClientWorkspace,
    FTWWorkspacePlanMapping,
    FTWWorkspacePlanMappingStatus,
    FTWLocalAgentJob,
    FTWLocalAgentJobStatus,
    FTWLocalAgentPairingCode,
    RawExtraction,
    Filing,
    FilingStatus,
    FieldRule,
    FieldRuleStatus,
    ReviewEvent,
    ShareFileOAuthToken,
    SourceEvidence,
)


def _saved_extraction_stages(raw: object) -> list[dict]:
    nested = raw.get("raw") if isinstance(raw, dict) else None
    stages = nested.get("extraction_stages") if isinstance(nested, dict) else None
    return [stage for stage in stages if isinstance(stage, dict)] if isinstance(stages, list) else []


def _source_evidence(raw: object, file_name: str, source_sha256: str) -> dict | None:
    if not isinstance(raw, dict) or raw.get('file_name') != file_name or raw.get('document_type') != 'SCHEDULE_A':
        return None
    nested = raw.get('raw') or {}
    if not isinstance(nested, dict) or not (
            (nested.get('independent_source_page_coverage') or {}).get('source_sha256') == source_sha256
            or any(isinstance(read, dict) and read.get('source_sha256') == source_sha256
                   for read in nested.get('local_ocr_source_reads', []))):
        return None
    evidence = {key: nested[key] for key in ('extraction_stages', 'semantic_resolution',
        'service_provider_disclosure_pages', 'local_ocr_source_reads') if key in nested}
    # Package worksheets describe sibling carriers. Only this hash-bound source
    # document's own summaries may constrain its independent roster proof.
    if isinstance(raw.get('schedule_a_worksheet_summaries'), list):
        evidence['document_worksheet_summaries'] = raw['schedule_a_worksheet_summaries']
    return evidence


class SourceVerificationConflict(Exception):
    """Abort a source recovery when the filing or a field changed concurrently."""


def _saved_schedule_a_ocr_reads(raw: object) -> list[dict]:
    nested = raw.get("raw") if isinstance(raw, dict) else None
    reads = nested.get("local_ocr_source_reads") if isinstance(nested, dict) else None
    return [read for read in reads if isinstance(read, dict)] if isinstance(reads, list) else []


FTWILLIAMS_FAILURE_LIST_PROJECTION = {
    "filing_id": 1,
    "status": 1,
    "comparison_year": 1,
    "customer_id": 1,
    "plan_id": 1,
    "year": 1,
    "ftw_customer_id": 1,
    "ftw_plan_id": 1,
    "plan_lookup": 1,
    "update_attempted_count": 1,
    "update_confirmed_count": 1,
    "update_remaining_count": 1,
    "error_message": 1,
    "client_error.title": 1,
    "client_error.message": 1,
    "client_error.next_action": 1,
    "client_error.code": 1,
    "active_failure": 1,
    "active_failure_reason": 1,
    "active_failure_client_error.title": 1,
    "active_failure_client_error.message": 1,
    "active_failure_client_error.next_action": 1,
    "active_failure_client_error.code": 1,
    "active_failure_type": 1,
    "active_failure_issue_count": 1,
    "active_failure_issue_groups": 1,
    "active_failure_at": 1,
    "failure_dismissed_at": 1,
    "failure_dismissed_reason": 1,
    "created_at": 1,
    "updated_at": 1,
}


FTWILLIAMS_REVIEW_SUMMARY_PROJECTION = {
    **FTWILLIAMS_FAILURE_LIST_PROJECTION,
    "update_diagnostics": 1,
    "fields": 1,
}


@dataclass
class FTWilliamsFailureRecord:
    filing: Filing
    review: FTWilliamsReview
    failed_audit: AuditLog | None = None


@dataclass
class FTWilliamsFailurePage:
    total: int
    counts: dict[str, int]
    records: list[FTWilliamsFailureRecord]


_DASHBOARD_XML_TAGS = {
    "dashboard_client_name": ("SponsorName", "PlanSponsorName", "SponsDfeName"),
    "dashboard_ein": ("EIN", "EmployerEIN", "SponsorEIN", "SponsEIN", "SponsDfeEIN"),
    "dashboard_plan_number": ("PlanNum", "PN", "PlanNumber", "SponsDfePlanNum"),
    "dashboard_plan_name": ("PlanName", "PlanNm"),
}

_DASHBOARD_PACKAGE_KEYS = {
    "dashboard_client_name": ("client_name", "client"),
    "dashboard_ein": ("ein", "company_employer_id", "customer_id"),
    "dashboard_plan_number": ("plan_number", "plan_num", "pn"),
    "dashboard_plan_name": ("plan_name",),
}


def dashboard_identity_values(source: dict) -> dict[str, str]:
    """Build the compact identity used by the dashboard list response."""
    proposed_xml = str(source.get("proposed_xml") or "")
    package_documents = source.get("package_documents") or []
    values: dict[str, str] = {}
    for field_name, tags in _DASHBOARD_XML_TAGS.items():
        value = ""
        for tag in tags:
            value = _xml_text(proposed_xml, tag)
            if value:
                break
        if not value:
            value = _package_text(package_documents, _DASHBOARD_PACKAGE_KEYS[field_name])
        if value:
            values[field_name] = value
    return values


def _xml_text(xml: str, tag: str) -> str:
    if not xml:
        return ""
    match = re.search(
        rf"<(?:[A-Za-z0-9_.-]+:)?{re.escape(tag)}(?:\s[^>]*)?>(.*?)</(?:[A-Za-z0-9_.-]+:)?{re.escape(tag)}>",
        xml,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()


def _package_text(package_documents: list[dict], keys: tuple[str, ...]) -> str:
    for document in package_documents:
        if not isinstance(document, dict):
            continue
        for key in keys:
            value = document.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def dashboard_sharefile_company_identity(source: dict) -> dict[str, str]:
    """Presentation identity only; never replace extracted sponsor/FTW identity.

    Older packages lack a client folder ID. Their full client folder path is
    the canonical fallback, excluding filing year, policy and carrier folders.
    Do not guess aliases from an extracted name or merge solely on an EIN.
    """
    if source.get("intake_source") != "SHAREFILE":
        return {}
    candidates: dict[str, str] = {}
    for document in source.get("package_documents") or []:
        if not isinstance(document, dict):
            continue
        name = str(document.get("client_name") or document.get("client") or "").strip()
        if not name:
            continue
        path = str(document.get("sharefile_path") or document.get("package_root_key") or "")
        parts = [part.strip() for part in path.split(" > ") if part.strip()]
        client_index = next((i for i, part in enumerate(parts) if part.casefold() == name.casefold()), None)
        folder_id = str(document.get("sharefile_client_folder_id") or "").strip()
        if folder_id:
            identity = f"folder:{folder_id}"
        elif client_index is not None:
            client_parts = parts[:client_index + 1]
            # Shared discovery records include this account-root breadcrumb;
            # legacy client-root scans omit it. Normalize only this known
            # prefix, not arbitrary ancestors (which distinguish clients).
            if client_index >= 2 and [part.casefold() for part in client_parts[:2]] == ["folders", "erisa pros"]:
                client_parts = client_parts[2:]
            identity = "path:" + " > ".join(client_parts).casefold()
        else:
            identity = f"name:{name.casefold()}"
        candidates[identity] = name
    # Conflicting client metadata must not silently combine unrelated clients.
    if len(candidates) != 1:
        return {}
    identity, name = next(iter(candidates.items()))
    scope = str(source.get("workspace_id") or "legacy")
    return {"dashboard_client_name": name, "dashboard_client_group_key": f"sharefile:{scope}:{identity}"}


def to_mongo(model):
    data = model.model_dump(mode="json", by_alias=False)
    data.pop("id", None)
    return data


def to_mongo_bson(model):
    """Serialize records that participate in Mongo date-range queries.

    JSON-mode Pydantic dumps turn datetimes into strings. Mongo cannot compare
    those strings with the native datetime values used by atomic expiry and
    lease queries, so local-agent records must retain BSON datetimes.
    """
    data = model.model_dump(mode="python", by_alias=False)
    data.pop("id", None)
    return data


def _mongo_update_value(value):
    """Convert nested API models into values the BSON encoder accepts."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=False)
    if isinstance(value, list):
        return [_mongo_update_value(item) for item in value]
    if isinstance(value, tuple):
        return [_mongo_update_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _mongo_update_value(item) for key, item in value.items()}
    return value


def from_mongo(data: dict, model):
    data = dict(data)
    data["id"] = str(data.pop("_id"))
    return model(**data)


class Repository:
    async def get_validation_run(self, run_id: str) -> AutomationValidationRun | None: ...
    async def create_validation_run(self, run: AutomationValidationRun) -> AutomationValidationRun: ...
    async def update_validation_run(self, run_id: str, values: dict) -> AutomationValidationRun: ...
    async def validation_hold_for_filing(self, filing_id: str) -> str | None: ...
    async def validation_hold_for_targets(self, targets: list[dict[str, str]]) -> str | None: ...
    async def get_validation_filing(self, filing_id: str) -> Filing | None: ...
    async def bind_validation_filing(self, filing: Filing, run_id: str, lease_id: str) -> Filing | None: ...
    async def ensure_indexes(self) -> None: ...
    async def create_filing(self, filing: Filing) -> Filing: ...
    async def create_import_filing(self, filing: Filing, filing_id: str) -> Filing: ...
    async def create_import_job(self, job: ExtractionJob, job_id: str) -> ExtractionJob: ...
    async def create_source_group_filing(self, filing: Filing) -> Filing: ...
    async def list_filings(self) -> list[Filing]: ...
    async def list_filing_package_summaries(self) -> list[Filing]: ...
    async def list_dashboard_filings(self) -> list[Filing]: ...
    async def get_dashboard_page(self, *, page=1, page_size=25, **filters):
        from app.services.dashboard import dashboard_page
        return dashboard_page(await self.list_dashboard_filings(), page=page, page_size=page_size, **filters)

    async def get_dashboard_company(self, company_key, **filters):
        from app.services.dashboard import dashboard_company_filings
        return dashboard_company_filings(await self.list_dashboard_filings(), company_key, **filters)
    async def get_filing(self, filing_id: str) -> Filing | None: ...
    async def get_filings_by_ids(self, filing_ids: set[str]) -> list[Filing]: ...
    async def update_filing(self, filing_id: str, values: dict) -> Filing | None: ...
    async def update_active_filing(self, filing_id: str, values: dict) -> Filing | None: ...
    async def save_broker_review(self, filing_id: str, expected_updated_at: datetime, values: dict) -> Filing | None: ...
    async def source_verification_evidence(self, filing_id: str, file_name: str, source_sha256: str) -> dict | None: ...
    async def save_source_verification(self, filing: Filing, fields: list[tuple[ExtractedField, ExtractedField]], values: dict, new_fields: list[ExtractedField] | None = None) -> Filing | None: ...
    async def try_acquire_automation_lease(self, filing_id: str, lease_id: str, seconds: int) -> bool: ...
    async def release_automation_lease(self, filing_id: str, lease_id: str) -> None: ...
    async def try_acquire_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool: ...
    async def renew_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool: ...
    async def release_ftw_plan_lease(self, plan_key: str, lease_id: str) -> None: ...
    async def add_fields(self, fields: list[ExtractedField]) -> list[ExtractedField]: ...
    async def replace_fields(self, filing_id: str, fields: list[ExtractedField]) -> list[ExtractedField]: ...
    async def replace_import_fields(self, filing_id: str, fields: list[ExtractedField], previous: list[ExtractedField]) -> list[ExtractedField]: ...
    async def clear_import_processing(self, filing_id: str, token: str, replacement: str | None = None) -> None: ...
    async def list_fields(self, filing_id: str) -> list[ExtractedField]: ...
    async def update_field(
        self,
        filing_id: str,
        field_id: str,
        proposed_value: str,
        *,
        status: ExtractedFieldStatus = ExtractedFieldStatus.EDITED,
        status_reason: str | None = None,
        confidence: float | None = None,
        keep_current_context: str | None = None,
        expected_unproposed_value: str | None = None,
        expected_status_reason: str | None = None,
        verified_evidence: SourceEvidence | None = None,
        expected_field: ExtractedField | None = None,
    ) -> ExtractedField | None: ...
    async def correct_extracted_value(self, field: ExtractedField, value: str, evidence: SourceEvidence, reason: str) -> ExtractedField | None: ...
    async def add_event(self, event: ReviewEvent) -> ReviewEvent: ...
    async def list_events(self, filing_id: str) -> list[ReviewEvent]: ...
    async def add_audit(self, audit: AuditLog) -> None: ...
    async def list_audit_logs(self, filing_id: str) -> list[AuditLog]: ...
    async def list_ftwilliams_audit_logs(self, since: datetime, limit: int = 100) -> list[AuditLog]: ...
    async def list_latest_ftwilliams_failure_audits(self, filing_ids: set[str]) -> list[AuditLog]: ...
    async def list_unresolved_ftwilliams_failure_audits(self) -> list[AuditLog]: ...
    async def list_failed_ftwilliams_reviews(self) -> list[FTWilliamsReview]: ...
    async def query_ftwilliams_failures(
        self,
        *,
        page: int,
        page_size: int,
        search: str = "",
        failure_type: FTWilliamsFailureType | None = None,
        failed_since: datetime | None = None,
    ) -> FTWilliamsFailurePage: ...
    async def get_ftwilliams_review(self, filing_id: str) -> FTWilliamsReview | None: ...
    async def get_ftwilliams_reviews_by_filing_ids(self, filing_ids: set[str]) -> list[FTWilliamsReview]: ...
    async def upsert_ftwilliams_review(self, review: FTWilliamsReview) -> FTWilliamsReview: ...
    async def save_ftw_attachment_count(self, filing_id: str, status: dict) -> None: ...
    async def get_ftwilliams_schema(self, cache_key: str) -> FTWilliamsSchemaSnapshot | None: ...
    async def upsert_ftwilliams_schema(self, snapshot: FTWilliamsSchemaSnapshot) -> FTWilliamsSchemaSnapshot: ...
    async def get_ftwilliams_plan_mapping(
        self,
        company_employer_id: str,
        plan_number: str,
        plan_name_key: str | None = None,
    ) -> FTWilliamsPlanMapping | None: ...
    async def list_ftwilliams_plan_mappings(
        self,
        year: str | None = None,
    ) -> list[FTWilliamsPlanMapping]: ...
    async def upsert_ftwilliams_plan_mapping(self, mapping: FTWilliamsPlanMapping) -> FTWilliamsPlanMapping: ...
    async def create_extraction_job(self, job: ExtractionJob) -> ExtractionJob: ...
    async def update_extraction_job(self, job_id: str, values: dict) -> ExtractionJob | None: ...
    async def list_extraction_jobs(self, filing_id: str) -> list[ExtractionJob]: ...
    async def add_raw_extraction(self, raw: RawExtraction) -> RawExtraction: ...
    async def schedule_a_extraction_stages(self, filing_id: str, job_id: str, file_name: str) -> list[dict]: ...
    async def schedule_a_ocr_reads(self, filing_id: str, job_id: str, file_name: str) -> list[dict]: ...
    async def get_sharefile_token(self) -> ShareFileOAuthToken | None: ...
    async def upsert_sharefile_token(self, token: ShareFileOAuthToken) -> ShareFileOAuthToken: ...
    async def get_filing_by_sharefile_item_id(self, item_id: str) -> Filing | None: ...
    async def list_filings_by_sharefile_item_ids(self, item_ids: set[str]) -> list[Filing]: ...
    async def list_waiting_sharefile_filings(self) -> list[Filing]: ...
    async def get_sharefile_file(self, item_id: str) -> dict | None: ...
    async def upsert_sharefile_file(self, item_id: str, values: dict) -> dict: ...
    async def upsert_sharefile_files(self, records: dict[str, dict]) -> None: ...
    async def mark_sharefile_file_deleted(self, item_id: str, reason: str | None = None) -> dict | None: ...
    async def list_sharefile_files(self) -> list[dict]: ...
    async def list_sharefile_files_by_item_ids(self, item_ids: set[str]) -> list[dict]: ...
    async def list_sharefile_files_by_package_roots(self, package_root_keys: set[str]) -> list[dict]: ...
    async def list_sharefile_files_by_package_folder_ids(self, folder_ids: set[str]) -> list[dict]: ...
    async def list_active_sharefile_file_summaries(self) -> list[dict]: ...
    async def get_sharefile_state(self, key: str) -> dict | None: ...
    async def upsert_sharefile_state(self, key: str, values: dict) -> dict: ...
    async def get_sharefile_suppression(self, item_id: str) -> dict | None: ...
    async def upsert_sharefile_suppression(self, item_id: str, values: dict) -> dict: ...
    async def delete_sharefile_suppression(self, item_id: str) -> bool: ...
    async def create_ftw_client_workspace(self, workspace: FTWClientWorkspace) -> FTWClientWorkspace: ...
    async def list_ftw_client_workspaces(self) -> list[FTWClientWorkspace]: ...
    async def get_ftw_client_workspace(self, workspace_id: str) -> FTWClientWorkspace | None: ...
    async def upsert_ftw_workspace_plan_mapping(self, mapping: FTWWorkspacePlanMapping) -> FTWWorkspacePlanMapping: ...
    async def list_ftw_workspace_plan_mappings(self, workspace_id: str) -> list[FTWWorkspacePlanMapping]: ...
    async def get_verified_ftw_workspace_plan_mapping(
        self,
        workspace_id: str,
        company_employer_id: str,
        plan_number: str,
        year: str,
    ) -> FTWWorkspacePlanMapping | None: ...
    async def create_ftw_local_agent_pairing_code(self, record: FTWLocalAgentPairingCode) -> FTWLocalAgentPairingCode: ...
    async def consume_ftw_local_agent_pairing_code(self, code_hash: str, now: datetime) -> FTWLocalAgentPairingCode | None: ...
    async def create_ftw_local_agent_device(self, device: FTWLocalAgentDevice) -> FTWLocalAgentDevice: ...
    async def get_ftw_local_agent_device_by_token_hash(self, token_hash: str) -> FTWLocalAgentDevice | None: ...
    async def list_ftw_local_agent_devices(self) -> list[FTWLocalAgentDevice]: ...
    async def update_ftw_local_agent_device(self, device_id: str, values: dict) -> FTWLocalAgentDevice | None: ...
    async def acquire_ftw_browser_lease(self, account: str, device_id: str, now: datetime, expires_at: datetime) -> bool: ...
    async def release_ftw_browser_lease(self, account: str, device_id: str) -> None: ...
    async def renew_ftw_pending_jobs(self, device: FTWLocalAgentDevice, expires_at: datetime) -> None: ...
    async def release_ftw_device_job(self, device_id: str, job_id: str) -> None: ...
    async def begin_ftw_job_verification(self, job_id: str) -> bool: ...
    async def expire_ftw_agent_claims(self, account: str, now: datetime) -> list[FTWLocalAgentJob]: ...
    async def list_ftw_pending_agent_jobs(self, account: str) -> list[FTWLocalAgentJob]: ...

    async def list_ftw_target_operation_history(self, account: str, year: str) -> list[FTWLocalAgentJob]: ...
    async def list_ftw_local_agent_jobs_for_filing(self, filing_id: str) -> list[FTWLocalAgentJob]: ...

    async def mark_ftw_job_dispatched(self, job_id: str, device_id: str, claim_token_hash: str, now: datetime) -> FTWLocalAgentJob | None: ...
    async def create_or_get_ftw_local_agent_job(self, job: FTWLocalAgentJob) -> FTWLocalAgentJob: ...
    async def claim_ftw_local_agent_job(self, device_id: str, expected_account: str, claim_token_hash: str, now: datetime, claim_expires_at: datetime, workspace_id: str | None = None) -> FTWLocalAgentJob | None: ...
    async def complete_ftw_local_agent_job(self, job_id: str, device_id: str, claim_token_hash: str, now: datetime, values: dict) -> FTWLocalAgentJob | None: ...
    async def get_ftw_local_agent_job(self, job_id: str) -> FTWLocalAgentJob | None: ...
    async def update_ftw_local_agent_job(self, job_id: str, values: dict) -> FTWLocalAgentJob | None: ...
    async def list_field_rule_versions(self, key: str | None = None) -> list[FieldRule]: ...
    async def save_field_rule_version(self, rule: FieldRule) -> FieldRule: ...


class MongoRepository(Repository):
    def __init__(self, uri: str):
        # Never let a dead Atlas socket or exhausted pool leave an HTTP
        # request pending until CloudFront returns a 504. PyMongo reconnects
        # automatically; these bounds make it abandon stale topology/pool
        # state and retry on a healthy connection promptly.
        self.client = AsyncIOMotorClient(
            uri,
            serverSelectionTimeoutMS=5_000,
            connectTimeoutMS=5_000,
            socketTimeoutMS=15_000,
            waitQueueTimeoutMS=5_000,
            timeoutMS=18_000,
            read_preference=ReadPreference.SECONDARY_PREFERRED,
        )
        db_name = uri.rsplit("/", 1)[-1].split("?", 1)[0] or "erisapros_dashboard"
        self.db = self.client[db_name]

    async def ensure_indexes(self) -> None:
        await self.db.ftw_send_operations.create_index([('state',1),('created_at',1)],name='ftw_send_queue_idx')
        await self.db.ftw_send_operations.create_index([('filing_id',1),('created_at',1)],name='ftw_send_filing_idx')
        await self.db.shared_plan_refresh_operations.create_index([('state',1),('created_at',1)],name='shared_plan_refresh_queue_idx')
        await self.db.field_decision_jobs.create_index([('state',1),('created_at',1)],name='field_decision_queue_idx')
        await self.db.field_decision_jobs.create_index([('filing_id',1),('state',1)],name='field_decision_filing_idx')
        await self.db.filing_import_outbox.create_index([('state', 1), ('created_at', 1)], name='content_import_dispatch_idx')
        await self.db.filing_import_identities.create_index([('filing_id', 1)], name='content_import_owner_filing_idx')
        await self.db.filing_import_snapshots.create_index([('filing_id', 1), ('created_at', 1)], name='content_import_history_idx')
        await self.db.automation_validation_runs.create_index("run_id", unique=True, name="validation_run_unique")
        await self.db.automation_validation_runs.create_index("filing_ids", name="validation_run_filings")
        await self.db.automation_validation_runs.create_index(
            [("suppress_writes", 1), ("targets.customer_id", 1), ("targets.plan_id", 1), ("targets.year", 1)],
            name="validation_run_targets",
        )
        await self.db.ftwilliams_schemas.create_index(
            "cache_key", name="ftwilliams_schema_cache_key_idx", unique=True
        )
        await self.db.sharefile_file_index.create_index(
            "item_id", name="sharefile_item_id_idx"
        )
        await self.db.sharefile_suppressions.create_index(
            "item_id", name="sharefile_suppression_item_idx", unique=True
        )
        await self.db.sharefile_file_index.create_index(
            "package_root_key", name="sharefile_package_root_idx"
        )
        await self.db.sharefile_file_index.create_index(
            "package_folder_id", name="sharefile_package_folder_idx", sparse=True
        )
        await self.db.sharefile_file_index.create_index(
            "package_key", name="sharefile_package_idx"
        )
        await self.db.filings.create_index(
            "sharefile_item_id", name="filing_sharefile_item_idx"
        )
        await self.db.filings.create_index(
            "package_documents.sharefile_item_id",
            name="filing_package_sharefile_item_idx",
        )
        await self.db.filings.create_index(
            [("status", 1), ("created_at", -1)],
            name="filing_status_created_idx",
        )
        await self.db.filings.create_index(
            [("created_at", -1)],
            name="filing_created_idx",
        )
        await self.db.extracted_fields.create_index(
            [("filing_id", 1), ("mapped_label", 1)],
            name="field_filing_label_idx",
        )
        await self.db.review_events.create_index(
            [("filing_id", 1), ("created_at", -1)],
            name="review_event_filing_created_idx",
        )
        await self.db.audit_logs.create_index(
            [("event", 1), ("created_at", -1)],
            name="audit_ftw_event_created_idx",
        )
        await self.db.audit_logs.create_index(
            [("filing_id", 1), ("created_at", -1)],
            name="audit_filing_created_idx",
        )
        await self.db.audit_logs.create_index(
            [("event", 1), ("filing_id", 1), ("created_at", -1)],
            name="audit_failure_queue_idx",
        )
        await self.db.extraction_jobs.create_index(
            [("filing_id", 1), ("created_at", -1)],
            name="job_filing_created_idx",
        )
        await self.db.ftwilliams_reviews.create_index(
            "filing_id",
            name="ftw_review_filing_idx",
        )
        await self.db.ftwilliams_reviews.create_index(
            [("status", 1), ("updated_at", -1)],
            name="ftw_review_status_updated_idx",
        )
        await self.db.ftwilliams_reviews.create_index(
            [("active_failure", 1), ("updated_at", -1)],
            name="ftw_review_active_failure_updated_idx",
        )
        await self.db.ftwilliams_reviews.create_index(
            [("active_failure", 1), ("active_failure_at", -1), ("filing_id", 1)],
            name="ftw_review_failure_date_filing_idx",
        )
        await self.db.ftwilliams_reviews.create_index(
            [("active_failure", 1), ("active_failure_type", 1), ("active_failure_at", -1)],
            name="ftw_review_failure_type_date_idx",
        )
        await self.db.ftwilliams_plan_mappings.create_index(
            [("company_employer_id", 1), ("plan_number", 1)],
            name="ftw_plan_mapping_identity_idx",
        )
        await self.db.ftwilliams_plan_mappings.create_index(
            [("company_employer_id", 1), ("plan_number", 1), ("plan_name_key", 1)],
            name="ftw_plan_mapping_exact_identity_idx",
        )
        await self.db.ftwilliams_plan_mappings.create_index(
            [("year", 1), ("updated_at", -1)],
            name="ftw_plan_mapping_year_updated_idx",
        )
        await self.db.field_rule_versions.create_index(
            [("key", 1), ("version", -1), ("created_at", -1)],
            name="field_rule_key_version_idx",
        )
        await self.db.ftw_local_agent_pairing_codes.create_index(
            "code_hash",
            name="ftw_local_agent_pairing_code_idx",
            unique=True,
        )
        await self.db.ftw_local_agent_pairing_codes.create_index(
            "expires_at",
            name="ftw_local_agent_pairing_expiry_idx",
            expireAfterSeconds=0,
        )
        await self.db.ftw_local_agent_devices.create_index(
            "token_hash",
            name="ftw_local_agent_device_token_idx",
            unique=True,
        )
        await self.db.ftw_local_agent_jobs.create_index(
            "idempotency_key",
            name="ftw_local_agent_job_idempotency_idx",
            unique=True,
        )
        await self.db.ftw_local_agent_jobs.create_index(
            [("status", 1), ("expires_at", 1), ("created_at", 1)],
            name="ftw_local_agent_job_claim_idx",
        )
        await self.db.ftw_client_workspaces.create_index(
            "slug",
            name="ftw_client_workspace_slug_idx",
            unique=True,
        )
        await self.db.ftw_workspace_plan_mappings.create_index(
            [("workspace_id", 1), ("company_employer_id", 1), ("plan_number", 1), ("year", 1)],
            name="ftw_workspace_plan_mapping_identity_idx",
            unique=True,
        )
        await self.db.ftw_local_agent_jobs.create_index(
            [("workspace_id", 1), ("assigned_device_id", 1), ("status", 1), ("expires_at", 1)],
            name="ftw_local_agent_workspace_job_claim_idx",
        )

    async def create_filing(self, filing: Filing) -> Filing:
        document = to_mongo(filing)
        identity = dashboard_identity_values(document)
        document.update(identity)
        result = await self.db.filings.insert_one(document)
        filing.id = str(result.inserted_id)
        for key, value in identity.items():
            setattr(filing, key, value)
        return filing

    async def create_source_group_filing(self, filing: Filing) -> Filing:
        from app.services.schedule_a_group_workflow import group_filing_id
        child_id=group_filing_id(filing)
        document=to_mongo(filing)
        document['_id']=ObjectId(child_id)
        try:
            stored=await self.db.filings.find_one_and_update(
                {'_id':ObjectId(child_id),'schedule_a_parent_filing_id':filing.schedule_a_parent_filing_id},
                {'$setOnInsert':document},upsert=True,return_document=ReturnDocument.AFTER)
        except DuplicateKeyError as exc:
            raise ValueError('Source group identity is already used by a different filing.') from exc
        return from_mongo(stored,Filing)

    async def create_import_filing(self, filing: Filing, filing_id: str) -> Filing:
        document = to_mongo(filing)
        document.update(dashboard_identity_values(document))
        document['_id'] = ObjectId(filing_id)
        try:
            stored = await self.db.filings.find_one_and_update(
                {'_id': ObjectId(filing_id), 'import_identity_key': filing.import_identity_key},
                {'$setOnInsert': document}, upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError as exc:
            raise ValueError('Import identity belongs to another filing.') from exc
        return from_mongo(stored, Filing)

    async def create_import_job(self, job: ExtractionJob, job_id: str) -> ExtractionJob:
        document = to_mongo(job)
        document['_id'] = ObjectId(job_id)
        try:
            stored = await self.db.extraction_jobs.find_one_and_update(
                {'_id': ObjectId(job_id), 'filing_id': job.filing_id},
                {'$setOnInsert': document}, upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError as exc:
            raise ValueError('Import job belongs to another filing.') from exc
        return from_mongo(stored, ExtractionJob)

    async def list_field_rule_versions(self, key: str | None = None) -> list[FieldRule]:
        query = {"key": key} if key else {}
        docs = await self.db.field_rule_versions.find(query).sort([("key", 1), ("version", -1), ("created_at", -1)]).to_list(2000)
        return [from_mongo(doc, FieldRule) for doc in docs]

    async def save_field_rule_version(self, rule: FieldRule) -> FieldRule:
        result = await self.db.field_rule_versions.insert_one(to_mongo(rule))
        rule.id = str(result.inserted_id)
        return rule

    async def list_filings(self) -> list[Filing]:
        docs = await self.db.filings.find({'schedule_a_parent_filing_id':None}).sort("created_at", -1).to_list(100)
        return [from_mongo(doc, Filing) for doc in docs]

    async def list_filing_package_summaries(self) -> list[Filing]:
        """Return only the fields needed to identify duplicate ShareFile packages.

        Intake calls this before a new package is created.  Keeping the query
        narrow prevents large extraction payloads from delaying an upload.
        """
        projection = {
            "file_name": 1,
            "content_type": 1,
            "file_size": 1,
            "s3_key": 1,
            "status": 1,
            "intake_source": 1,
            "sharefile_item_id": 1,
            "package_documents.package_key": 1,
            "package_documents.package_root_key": 1,
            "package_documents.document_type": 1,
            "package_documents.sharefile_item_id": 1,
            "package_documents.file_size": 1,
            "package_documents.sharefile_modified_at": 1,
            "package_documents.metadata_signature": 1,
            "created_at": 1,
            "updated_at": 1,
        }
        docs = await self.db.filings.find(
            {"status": {"$nin": ["DELETED", "SUPERSEDED"]},'schedule_a_parent_filing_id':None},
            projection,
        ).sort("created_at", -1).to_list(100)
        return [from_mongo(doc, Filing) for doc in docs]

    async def get_dashboard_page(self, *, page=1, page_size=25, **filters):
        from app.services.dashboard_mongo import mongo_dashboard_page
        return await mongo_dashboard_page(self, page=page, page_size=page_size, **filters)

    async def get_dashboard_company(self, company_key, **filters):
        from app.services.dashboard_mongo import mongo_dashboard_company
        return await mongo_dashboard_company(self, company_key, **filters)

    async def list_dashboard_filings(self) -> list[Filing]:
        # The dashboard does not need extraction payloads, worksheet tables,
        # broker rows, storage metadata, or approval timestamps. Avoid pulling
        # those potentially large fields across Atlas for every page refresh.
        projection = {
            "last_duplicate_detected_at":1,"last_duplicate_file_name":1,"last_retry_requested_at":1,
            "retry_job_id":1,"skipped_broker_count":1,
            "file_name": 1,
            "content_type": 1,
            "file_size": 1,
            "document_type": 1,
            "package_document_count": 1,
            "status": 1,
            "s3_key": 1,
            "dashboard_client_name": 1,
            "workspace_id": 1,
            "package_documents.client_name": 1,
            "package_documents.client": 1,
            "package_documents.sharefile_path": 1,
            "package_documents.package_root_key": 1,
            "package_documents.sharefile_client_folder_id": 1,
            "dashboard_ein": 1,
            "dashboard_plan_number": 1,
            "dashboard_plan_name": 1,
            "intake_source": 1,
            "extraction_provider": 1,
            "overall_confidence": 1,
            "missing_high_priority_count": 1,
            "missing_medium_priority_count": 1,
            "missing_low_priority_count": 1,
            "low_confidence_count": 1,
            "unmapped_count": 1,
            "review_field_count": 1,
            "found_field_count": 1,
            "excluded_field_count": 1,
            "decision_required_count": 1,
            "blocked_field_count": 1,
            "will_update_count": 1,
            "kept_current_count": 1,
            "skipped_empty_count": 1,
            "unchanged_count": 1,
            "schedule_a_contract_type": 1,
            "schedule_a_contract_type_reason": 1,
            "schedule_a_contract_type_confirmed": 1,
            "schedule_a_contract_type_confidence": 1,
            "schedule_a_contract_type_evidence": 1,
            "ftw_schedule_a_contract_type": 1,
            "ftw_schedule_a_contract_type_reason": 1,
            "automation_status": 1,
            "automation_reasons": 1,
            "automation_next_action": 1,
            "automation_policy_version": 1,
            "automation_last_evaluated_at": 1,
            "automation_completed_at": 1,
            "verified_update_count": 1,
            "verified_update_at": 1,
            "verified_update_action": 1,
            "verified_receipt_id": 1,
            "automation_run_id": 1,
            "automation_validation_run_id": 1,
            "schedule_a_group_ids": 1,
            "automation_bring_forward_target_key": 1,
            "automation_bring_forward_submitted_at": 1,
            "automation_bring_forward_verified_at": 1,
            "automation_bring_forward_before_record_ids": 1,
            "automation_bring_forward_new_record_ids": 1,
            "error_message": 1,
            "rejection_reason": 1,
            "created_at": 1,
            "updated_at": 1,
        }
        # Atlas replicas can lag badly under bulk extraction load. This is a
        # user-facing operational view, so read it from the primary instead of
        # waiting on the process-wide secondary-preferred connection policy.
        dashboard_filings = self.db.filings.with_options(
            read_preference=ReadPreference.PRIMARY
        )
        cursor = dashboard_filings.find(
            {"status": {"$nin": ["SUPERSEDED", "DELETED"]},'schedule_a_parent_filing_id':None},
            projection,
        ).sort("created_at", -1).batch_size(1_000)
        docs = await cursor.to_list(length=None)
        for doc in docs:
            doc.update(dashboard_sharefile_company_identity(doc))
            # Only compact identity is returned; no worksheet/extraction payload.
            doc.pop("package_documents", None)
        return [from_mongo(doc, Filing) for doc in docs]

    async def get_filing(self, filing_id: str) -> Filing | None:
        if not ObjectId.is_valid(filing_id):
            return None
        doc = await self.db.filings.find_one({"_id": ObjectId(filing_id)})
        return from_mongo(doc, Filing) if doc else None

    async def get_validation_run(self, run_id: str) -> AutomationValidationRun | None:
        doc = await self.db.automation_validation_runs.with_options(read_preference=ReadPreference.PRIMARY).find_one({"run_id": run_id})
        return AutomationValidationRun.model_validate(doc) if doc else None

    async def create_validation_run(self, run: AutomationValidationRun) -> AutomationValidationRun:
        doc = await self.db.automation_validation_runs.find_one_and_update(
            {"run_id": run.run_id}, {"$setOnInsert": run.model_dump(mode="python")},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        return AutomationValidationRun.model_validate(doc)

    async def update_validation_run(self, run_id: str, values: dict) -> AutomationValidationRun:
        doc = await self.db.automation_validation_runs.find_one_and_update(
            {"run_id": run_id}, {"$set": _mongo_update_value(values)}, return_document=ReturnDocument.AFTER,
        )
        if not doc:
            raise ValueError("Validation run not found.")
        return AutomationValidationRun.model_validate(doc)

    async def validation_hold_for_filing(self, filing_id: str) -> str | None:
        # Authorization reads cannot use the repository's secondary-preferred default.
        run = await self.db.automation_validation_runs.with_options(read_preference=ReadPreference.PRIMARY).find_one(
            {"filing_ids": filing_id, "suppress_writes": True}, {"run_id": 1},
        )
        if run:
            return run["run_id"]
        if not ObjectId.is_valid(filing_id):
            return None
        doc = await self.db.filings.with_options(read_preference=ReadPreference.PRIMARY).find_one(
            {"_id": ObjectId(filing_id)}, {"automation_validation_run_id": 1,'schedule_a_parent_filing_id':1},
        )
        # A lost run record must not turn a bound filing into a write-authorized one.
        if (doc or {}).get('automation_validation_run_id'):return doc['automation_validation_run_id']
        parent_id=(doc or {}).get('schedule_a_parent_filing_id')
        if parent_id and parent_id!=filing_id and ObjectId.is_valid(parent_id):
            run=await self.db.automation_validation_runs.with_options(read_preference=ReadPreference.PRIMARY).find_one(
                {'filing_ids':parent_id,'suppress_writes':True},{'run_id':1})
            if run:return run['run_id']
            parent=await self.db.filings.with_options(read_preference=ReadPreference.PRIMARY).find_one(
                {'_id':ObjectId(parent_id)},{'automation_validation_run_id':1})
            return (parent or {}).get('automation_validation_run_id')
        return None

    async def validation_hold_for_targets(self, targets: list[dict[str, str]]) -> str | None:
        query = {"suppress_writes": True}
        if targets:
            query["$or"] = [{"targets": {"$elemMatch": target}} for target in targets]
        doc = await self.db.automation_validation_runs.with_options(read_preference=ReadPreference.PRIMARY).find_one(query, {"run_id": 1})
        return doc["run_id"] if doc else None

    async def get_validation_filing(self, filing_id: str) -> Filing | None:
        if not ObjectId.is_valid(filing_id):
            return None
        doc = await self.db.filings.with_options(read_preference=ReadPreference.PRIMARY).find_one({"_id": ObjectId(filing_id)})
        return from_mongo(doc, Filing) if doc else None

    async def bind_validation_filing(self, filing: Filing, run_id: str, lease_id: str) -> Filing | None:
        if not ObjectId.is_valid(filing.id):
            return None
        # Only bind metadata. Operational counters may change while a large
        # scope is reserved; source identity and lease ownership must not.
        doc = await self.db.filings.find_one_and_update(
            {"_id":ObjectId(filing.id),"automation_lease_id":lease_id,"s3_key":filing.s3_key,
             "package_documents":_mongo_update_value(filing.package_documents),
             "status":{"$nin":["DELETED","SUPERSEDED"]},
             "automation_validation_run_id":{"$in":[None,run_id]}},
            {"$set":{"automation_validation_run_id":run_id,"updated_at":datetime.utcnow()}},
            return_document=ReturnDocument.AFTER)
        return from_mongo(doc,Filing) if doc else None

    async def get_filings_by_ids(self, filing_ids: set[str]) -> list[Filing]:
        object_ids = [ObjectId(value) for value in filing_ids if ObjectId.is_valid(value)]
        if not object_ids:
            return []
        docs = await self.db.filings.find(
            {"_id": {"$in": object_ids}},
            {
                "file_name": 1,
                "content_type": 1,
                "file_size": 1,
                "s3_key": 1,
                "status": 1,
                "created_at": 1,
                "updated_at": 1,
                # Group overview and parent counters consume these values.
                # Omitting them constructs default disabled/empty Filing
                # models and makes existing, ready children look unavailable.
                "schedule_a_parent_filing_id": 1,
                "schedule_a_source_group": 1,
                "automation_status": 1,
                "automation_reasons": 1,
                "decision_required_count": 1,
                "blocked_field_count": 1,
                "will_update_count": 1,
                "kept_current_count": 1,
                "skipped_empty_count": 1,
                "unchanged_count": 1,
            },
        ).to_list(len(object_ids))
        return [from_mongo(doc, Filing) for doc in docs]

    async def update_filing(self, filing_id: str, values: dict) -> Filing | None:
        if not ObjectId.is_valid(filing_id):
            return None
        values = {key: _mongo_update_value(value) for key, value in values.items()}
        if "proposed_xml" in values or "package_documents" in values:
            values.update(dashboard_identity_values(values))
        values["updated_at"] = datetime.utcnow()
        doc = await self.db.filings.find_one_and_update({"_id": ObjectId(filing_id)}, {"$set": values}, return_document=ReturnDocument.AFTER)
        return from_mongo(doc, Filing) if doc else None

    async def save_broker_review(self, filing_id: str, expected_updated_at: datetime, values: dict) -> Filing | None:
        if not ObjectId.is_valid(filing_id):
            return None
        values = {key: _mongo_update_value(value) for key, value in values.items()}
        values['updated_at'] = datetime.utcnow()
        doc = await self.db.filings.find_one_and_update(
            {'_id': ObjectId(filing_id), 'updated_at': _mongo_update_value(expected_updated_at)},
            {'$set': values}, return_document=ReturnDocument.AFTER)
        return from_mongo(doc, Filing) if doc else None

    async def update_active_filing(self, filing_id: str, values: dict) -> Filing | None:
        if not ObjectId.is_valid(filing_id):
            return None
        values = {key: _mongo_update_value(value) for key, value in values.items()}
        if 'proposed_xml' in values or 'package_documents' in values:
            values.update(dashboard_identity_values(values))
        values['updated_at'] = datetime.utcnow()
        doc = await self.db.filings.find_one_and_update(
            {'_id': ObjectId(filing_id), 'status': {'$nin': ['DELETED', 'SUPERSEDED']}},
            {'$set': values}, return_document=ReturnDocument.AFTER)
        return from_mongo(doc, Filing) if doc else None

    async def source_verification_evidence(self, filing_id: str, file_name: str, source_sha256: str) -> dict | None:
        doc = await self.db.raw_extractions.find_one({'filing_id': filing_id,
            'raw.file_name': file_name, 'raw.document_type': 'SCHEDULE_A',
            '$or': [{'raw.raw.independent_source_page_coverage.source_sha256': source_sha256},
                    {'raw.raw.local_ocr_source_reads.source_sha256': source_sha256}]},
            {'raw.raw.extraction_stages': 1, 'raw.raw.semantic_resolution': 1,
             'raw.raw.service_provider_disclosure_pages': 1, 'raw.raw.local_ocr_source_reads': 1,
             'raw.raw.independent_source_page_coverage': 1, 'raw.file_name': 1, 'raw.document_type': 1,
             'raw.schedule_a_worksheet_summaries': 1},
            sort=[('created_at', -1)])
        return _source_evidence(doc.get('raw'), file_name, source_sha256) if doc else None

    async def save_source_verification(self, filing: Filing, fields: list[tuple[ExtractedField, ExtractedField]], values: dict, new_fields: list[ExtractedField] | None = None) -> Filing | None:
        if not ObjectId.is_valid(filing.id):
            return None
        expected = {'_id': ObjectId(filing.id), 'updated_at': {'$in': [filing.updated_at,
            filing.model_dump(mode='json')['updated_at']]}, 's3_key': filing.s3_key,
            'package_documents': _mongo_update_value(filing.package_documents)}
        try:
            async with await self.client.start_session() as session:
                async with session.start_transaction(read_preference=ReadPreference.PRIMARY):
                    update = {**{k: _mongo_update_value(v) for k,v in values.items()}, 'updated_at': datetime.utcnow()}
                    doc = await self.db.filings.find_one_and_update(expected, {'$set': update},
                        session=session, return_document=ReturnDocument.AFTER)
                    if not doc:
                        raise SourceVerificationConflict()
                    for added in new_fields or []:
                        if await self.db.extracted_fields.find_one({'filing_id':filing.id,
                                'mapped_rule_key':added.mapped_rule_key},session=session):
                            raise SourceVerificationConflict()
                        inserted=await self.db.extracted_fields.insert_one(to_mongo(added),session=session)
                        added.id=str(inserted.inserted_id)
                    for before, after in fields:
                        previous = to_mongo(before)
                        field_filter = {'_id': ObjectId(before.id), 'filing_id': filing.id,
                            'value': before.value, 'proposed_value': before.proposed_value,
                            'status': before.status.value, 'updated_at': {'$in': [before.updated_at, previous['updated_at']]}}
                        result = await self.db.extracted_fields.update_one(field_filter,
                            {'$set': to_mongo(after)}, session=session)
                        if result.matched_count != 1:
                            raise SourceVerificationConflict()
            return from_mongo(doc, Filing)
        except SourceVerificationConflict:
            return None

    async def try_acquire_automation_lease(self, filing_id: str, lease_id: str, seconds: int) -> bool:
        if not ObjectId.is_valid(filing_id):
            return False
        now = datetime.utcnow()
        doc = await self.db.filings.find_one_and_update(
            {
                "_id": ObjectId(filing_id),
                "$or": [
                    {"automation_lease_id": lease_id},
                    {"automation_lease_id": None},
                    {"automation_lease_id": {"$exists": False}},
                    {"automation_lease_expires_at": {"$lte": now}},
                ],
            },
            {
                "$set": {
                    "automation_lease_id": lease_id,
                    "automation_lease_expires_at": now + timedelta(seconds=max(30, seconds)),
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return doc is not None

    async def release_automation_lease(self, filing_id: str, lease_id: str) -> None:
        if not ObjectId.is_valid(filing_id):
            return
        await self.db.filings.update_one(
            {"_id": ObjectId(filing_id), "automation_lease_id": lease_id},
            {"$set": {"automation_lease_id": None, "automation_lease_expires_at": None}},
        )

    async def try_acquire_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool:
        now = datetime.utcnow()
        try:
            doc = await self.db.ftw_automation_plan_leases.find_one_and_update(
                {
                    "_id": plan_key,
                    "$or": [
                        {"lease_id": lease_id},
                        {"lease_id": None},
                        {"lease_id": {"$exists": False}},
                        {"expires_at": {"$lte": now}},
                    ],
                },
                {
                    "$set": {
                        "lease_id": lease_id,
                        "expires_at": now + timedelta(seconds=max(30, seconds)),
                        "updated_at": now,
                    },
                    "$setOnInsert": {"created_at": now},
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # A different process owns the unique plan/year lease.
            return False
        return bool(doc and doc.get("lease_id") == lease_id)

    async def renew_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool:
        now = datetime.utcnow()
        result = await self.db.ftw_automation_plan_leases.update_one(
            {"_id": plan_key, "lease_id": lease_id, "expires_at": {"$gt": now}},
            {"$set": {"expires_at": now + timedelta(seconds=max(30, seconds)), "updated_at": now}},
        )
        return bool(result.matched_count)

    async def release_ftw_plan_lease(self, plan_key: str, lease_id: str) -> None:
        await self.db.ftw_automation_plan_leases.update_one(
            {"_id": plan_key, "lease_id": lease_id},
            {"$set": {"lease_id": None, "expires_at": None, "updated_at": datetime.utcnow()}},
        )

    async def add_fields(self, fields: list[ExtractedField]) -> list[ExtractedField]:
        if not fields:
            return []
        docs = [to_mongo(field) for field in fields]
        result = await self.db.extracted_fields.insert_many(docs)
        for field, inserted_id in zip(fields, result.inserted_ids):
            field.id = str(inserted_id)
        return fields

    async def replace_fields(self, filing_id: str, fields: list[ExtractedField]) -> list[ExtractedField]:
        await self.db.extracted_fields.delete_many({"filing_id": filing_id})
        return await self.add_fields(fields)

    async def replace_import_fields(self, filing_id, fields, previous):
        old = {f.id: f for f in previous}
        for field in fields:
            field.id = field.id or str(ObjectId())
            document = to_mongo(field)
            document['_id'] = ObjectId(field.id)
            if field.id in old:
                before = old[field.id]
                revision = {'$or': [{'decision_revision': before.decision_revision}]}
                if before.decision_revision == 0:
                    revision['$or'].append({'decision_revision': {'$exists': False}})
                query = {'_id': ObjectId(field.id), 'filing_id': filing_id,
                         'updated_at': {'$in': [before.updated_at, before.model_dump(mode='json')['updated_at']]}, **revision}
                result = await self.db.extracted_fields.replace_one(query, document)
                if result.matched_count != 1:
                    raise ValueError('A reviewer choice changed while extraction was finishing; refresh before retrying.')
            else:
                await self.db.extracted_fields.insert_one(document)
        retained = {f.id for f in fields}
        for field_id, before in old.items():
            if field_id in retained:
                continue
            query = {'_id': ObjectId(field_id), 'filing_id': filing_id,
                     'updated_at': {'$in': [before.updated_at, before.model_dump(mode='json')['updated_at']]},
                     'pending_decision_id': None}
            result = await self.db.extracted_fields.delete_one(query)
            if result.deleted_count != 1:
                raise ValueError('A reviewer choice changed while extraction was finishing; refresh before retrying.')
        return fields

    async def clear_import_processing(self, filing_id, token, replacement=None):
        await self.db.filings.update_one({'_id': ObjectId(filing_id), 'import_reprocessing_job_id': token},
                                        {'$set': {'import_reprocessing_job_id': replacement}})

    async def list_fields(self, filing_id: str) -> list[ExtractedField]:
        docs = await self.db.extracted_fields.find({"filing_id": filing_id}).sort("mapped_label", 1).to_list(500)
        return [from_mongo(doc, ExtractedField) for doc in docs]

    async def update_field(
        self,
        filing_id: str,
        field_id: str,
        proposed_value: str,
        *,
        status: ExtractedFieldStatus = ExtractedFieldStatus.EDITED,
        status_reason: str | None = None,
        confidence: float | None = None,
        keep_current_context: str | None = None,
        expected_unproposed_value: str | None = None,
        expected_status_reason: str | None = None,
        verified_evidence: SourceEvidence | None = None,
        expected_field: ExtractedField | None = None,
    ) -> ExtractedField | None:
        if not ObjectId.is_valid(field_id):
            return None
        updates = {
            "proposed_value": proposed_value,
            "keep_current_context": keep_current_context,
            "status": status,
            "updated_at": datetime.utcnow(),
        }
        if status_reason is not None:
            updates["status_reason"] = status_reason
        if confidence is not None:
            updates["confidence"] = confidence
        if verified_evidence is not None:
            updates.update(page=verified_evidence.page, source_text=verified_evidence.source_text)
        query = {"_id": ObjectId(field_id), "filing_id": filing_id}
        from app.services.decision_context import active_decision
        command=active_decision.get()
        updates['applied_decision_id']=None
        if command and command['field_id']==field_id:
            query.update(pending_decision_id=command['operation_id'],decision_revision=command['revision'])
            updates['applied_decision_id']=command['operation_id']
            snapshot=dict(command['field_snapshot'])
            timestamp=snapshot['updated_at']
            if isinstance(timestamp,str):timestamp=datetime.fromisoformat(timestamp)
            snapshot['updated_at']={'$in':[timestamp,timestamp.isoformat()]}
            query['$and']=[{'$or':[{'applied_decision_id':command['operation_id']},snapshot]}]
        if expected_field is not None:
            if expected_field.id != field_id or expected_field.filing_id != filing_id:
                return None
            query.update(value=expected_field.value, proposed_value=expected_field.proposed_value,
                         status=expected_field.status.value, page=expected_field.page, source_text=expected_field.source_text,
                         updated_at={"$in": [expected_field.updated_at, expected_field.model_dump(mode="json")["updated_at"]]})
        if expected_unproposed_value is not None:
            query.update(value=expected_unproposed_value, proposed_value="", status=ExtractedFieldStatus.LOW_CONFIDENCE.value)
        if expected_status_reason is not None:
            query["status_reason"] = expected_status_reason
        doc = await self.db.extracted_fields.find_one_and_update(
            query,
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, ExtractedField) if doc else None

    async def correct_extracted_value(self, field: ExtractedField, value: str, evidence: SourceEvidence, reason: str) -> ExtractedField | None:
        if not ObjectId.is_valid(field.id):
            return None
        # Extraction inserts use JSON timestamps. Field edits store BSON dates.
        serialized_timestamp = field.model_dump(mode="json", include={"updated_at"})["updated_at"]
        doc = await self.db.extracted_fields.find_one_and_update(
            {"_id": ObjectId(field.id), "filing_id": field.filing_id,
             "updated_at": {"$in": [field.updated_at, serialized_timestamp]},
             "value": field.value, "proposed_value": field.proposed_value, "status": field.status},
            {"$set": {"value": value, "proposed_value": value, "page": evidence.page,
                      "source_text": evidence.source_text, "status_reason": reason, "updated_at": datetime.utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, ExtractedField) if doc else None

    async def add_event(self, event: ReviewEvent) -> ReviewEvent:
        result = await self.db.review_events.insert_one(to_mongo(event))
        event.id = str(result.inserted_id)
        return event

    async def list_events(self, filing_id: str) -> list[ReviewEvent]:
        docs = await self.db.review_events.find({"filing_id": filing_id}).sort("created_at", -1).to_list(100)
        return [from_mongo(doc, ReviewEvent) for doc in docs]

    async def add_audit(self, audit: AuditLog) -> None:
        await self.db.audit_logs.insert_one(to_mongo(audit))

    async def list_audit_logs(self, filing_id: str) -> list[AuditLog]:
        docs = await self.db.audit_logs.find({"filing_id": filing_id}).sort("created_at", -1).to_list(200)
        return [from_mongo(doc, AuditLog) for doc in docs]

    async def list_ftwilliams_audit_logs(self, since: datetime, limit: int = 100) -> list[AuditLog]:
        events = list(FTWILLIAMS_HISTORY_EVENTS)
        docs = await (
            self.db.audit_logs.find({"event": {"$in": events}, "created_at": {"$gte": since}})
            .sort("created_at", -1)
            .to_list(limit)
        )
        return [from_mongo(doc, AuditLog) for doc in docs]

    async def list_latest_ftwilliams_failure_audits(self, filing_ids: set[str]) -> list[AuditLog]:
        if not filing_ids:
            return []
        pipeline = [
            {"$match": {"event": {"$in": ["FTWILLIAMS_UPDATE_FAILED", "FTWILLIAMS_UPDATE_UNKNOWN"]}, "filing_id": {"$in": sorted(filing_ids)}}},
            {"$sort": {"created_at": -1}},
            {"$group": {"_id": "$filing_id", "record": {"$first": "$$ROOT"}}},
            {"$replaceRoot": {"newRoot": "$record"}},
        ]
        docs = await self.db.audit_logs.aggregate(pipeline).to_list(len(filing_ids))
        return [from_mongo(doc, AuditLog) for doc in docs]

    async def list_unresolved_ftwilliams_failure_audits(self) -> list[AuditLog]:
        pipeline = [
            {"$match": {"event": {"$in": sorted(FTWILLIAMS_FAILURE_LIFECYCLE_EVENTS)}, "filing_id": {"$ne": None}}},
            {"$sort": {"created_at": -1, "_id": -1}},
            {"$group": {"_id": "$filing_id", "record": {"$first": "$$ROOT"}}},
            {
                "$match": {
                    "record.event": {
                        "$in": ["FTWILLIAMS_UPDATE_FAILED", "FTWILLIAMS_UPDATE_UNKNOWN"]
                    }
                }
            },
            {"$replaceRoot": {"newRoot": "$record"}},
            {"$sort": {"created_at": -1}},
            {"$limit": 100},
        ]
        docs = await self.db.audit_logs.aggregate(pipeline).to_list(100)
        return [from_mongo(doc, AuditLog) for doc in docs]

    async def get_ftwilliams_review(self, filing_id: str) -> FTWilliamsReview | None:
        doc = await self.db.ftwilliams_reviews.find_one({"filing_id": filing_id})
        return from_mongo(doc, FTWilliamsReview) if doc else None

    async def get_ftwilliams_reviews_by_filing_ids(self, filing_ids: set[str]) -> list[FTWilliamsReview]:
        if not filing_ids:
            return []
        docs = await self.db.ftwilliams_reviews.find(
            {"filing_id": {"$in": sorted(filing_ids)}},
            FTWILLIAMS_REVIEW_SUMMARY_PROJECTION,
        ).to_list(len(filing_ids))
        return [from_mongo(doc, FTWilliamsReview) for doc in docs]

    async def list_failed_ftwilliams_reviews(self) -> list[FTWilliamsReview]:
        docs = await self.db.ftwilliams_reviews.find(
            {
                "$or": [
                    {"active_failure": True},
                    {
                        "active_failure": {"$exists": False},
                        "failure_dismissed_at": {"$exists": False},
                        "status": {"$in": ["UPDATE_FAILED", "UPDATE_UNKNOWN"]},
                    },
                ]
            },
            FTWILLIAMS_REVIEW_SUMMARY_PROJECTION,
        ).sort("updated_at", -1).to_list(100)
        return [from_mongo(doc, FTWilliamsReview) for doc in docs]

    async def query_ftwilliams_failures(
        self,
        *,
        page: int,
        page_size: int,
        search: str = "",
        failure_type: FTWilliamsFailureType | None = None,
        failed_since: datetime | None = None,
    ) -> FTWilliamsFailurePage:
        failure_text = {
            "$toLower": {
                "$concat": [
                    {"$ifNull": ["$active_failure_client_error.message", ""]},
                    " ",
                    {"$ifNull": ["$client_error.message", ""]},
                    " ",
                    {"$ifNull": ["$active_failure_reason", ""]},
                    " ",
                    {"$ifNull": ["$error_message", ""]},
                    " ",
                    {"$ifNull": ["$active_failure_client_error.next_action", ""]},
                    " ",
                    {"$ifNull": ["$status", ""]},
                ]
            }
        }
        computed_type = {
            "$ifNull": [
                "$active_failure_type",
                {
                    "$switch": {
                        "branches": [
                            {
                                "case": {"$regexMatch": {"input": failure_text, "regex": r"\b(plan|mapping|customer|identifier|match|ein|pn|ftw id|plan id|customer id)\b"}},
                                "then": FTWilliamsFailureType.NEEDS_PLAN_MATCH.value,
                            },
                            {
                                "case": {"$regexMatch": {"input": failure_text, "regex": r"\b(field|xml|form|checkbox|edit check|value|line|schedule|payload|invalid)\b"}},
                                "then": FTWilliamsFailureType.NEEDS_DATA_FIX.value,
                            },
                            {
                                "case": {"$regexMatch": {"input": failure_text, "regex": r"\b(login|session|credential|auth|unauthorized|forbidden|token|permission|network|timeout|connection|service unavailable|gateway|rate limit)\b"}},
                                "then": FTWilliamsFailureType.NEEDS_SERVICE_CHECK.value,
                            },
                        ],
                        "default": FTWilliamsFailureType.NEEDS_RETRY.value,
                    }
                },
            ]
        }
        pipeline: list[dict] = [
            {
                "$match": {
                    "$or": [
                        {"active_failure": True},
                        {
                            "active_failure": {"$exists": False},
                            "failure_dismissed_at": {"$exists": False},
                            "status": {"$in": ["UPDATE_FAILED", "UPDATE_UNKNOWN"]},
                        },
                    ]
                }
            },
            {
                "$addFields": {
                    "effective_failure_date": {"$ifNull": ["$active_failure_at", "$updated_at"]},
                    "effective_failure_text": failure_text,
                    "effective_failure_type": computed_type,
                    "failure_filing_object_id": {
                        "$convert": {
                            "input": "$filing_id",
                            "to": "objectId",
                            "onError": None,
                            "onNull": None,
                        }
                    },
                }
            },
        ]
        if failed_since:
            pipeline.append({"$match": {"effective_failure_date": {"$gte": failed_since}}})
        pipeline.extend(
            [
                {
                    "$lookup": {
                        "from": "filings",
                        "let": {"failure_filing_object_id": "$failure_filing_object_id"},
                        "pipeline": [
                            {
                                "$match": {
                                    "$expr": {
                                        "$eq": [
                                            "$_id",
                                            "$$failure_filing_object_id",
                                        ]
                                    },
                                    "status": {"$nin": ["SUPERSEDED", "DELETED"]},
                                }
                            },
                            {
                                "$project": {
                                    "file_name": 1,
                                    "content_type": 1,
                                    "file_size": 1,
                                    "s3_key": 1,
                                    "status": 1,
                                    "created_at": 1,
                                    "updated_at": 1,
                                }
                            },
                        ],
                        "as": "failure_filing",
                    }
                },
                {"$unwind": "$failure_filing"},
            ]
        )
        if search.strip():
            pattern = re.escape(search.strip())
            pipeline.append(
                {
                    "$match": {
                        "$or": [
                            {"effective_failure_text": {"$regex": pattern, "$options": "i"}},
                            {"failure_filing.file_name": {"$regex": pattern, "$options": "i"}},
                            {"plan_lookup.plan_name": {"$regex": pattern, "$options": "i"}},
                            {"plan_lookup.sponsor_name": {"$regex": pattern, "$options": "i"}},
                            {"plan_lookup.company_employer_id": {"$regex": pattern, "$options": "i"}},
                            {"plan_lookup.plan_number": {"$regex": pattern, "$options": "i"}},
                            {"ftw_customer_id": {"$regex": pattern, "$options": "i"}},
                            {"ftw_plan_id": {"$regex": pattern, "$options": "i"}},
                        ]
                    }
                }
            )

        projected: dict[str, object] = {
            "filing": "$failure_filing",
            "effective_failure_date": 1,
            "effective_failure_type": 1,
            "review._id": "$_id",
        }
        for key in FTWILLIAMS_FAILURE_LIST_PROJECTION:
            projected[f"review.{key}"] = f"${key}"
        pipeline.append({"$project": projected})

        selected_match = (
            [{"$match": {"effective_failure_type": failure_type.value}}]
            if failure_type
            else []
        )
        offset = max(0, (page - 1) * page_size)
        pipeline.append(
            {
                "$facet": {
                    "total": [*selected_match, {"$count": "value"}],
                    "counts": [
                        {"$group": {"_id": "$effective_failure_type", "value": {"$sum": 1}}}
                    ],
                    "items": [
                        *selected_match,
                        {"$sort": {"effective_failure_date": -1, "review._id": -1}},
                        {"$skip": offset},
                        {"$limit": page_size},
                    ],
                }
            }
        )
        rows = await self.db.ftwilliams_reviews.aggregate(pipeline, allowDiskUse=False).to_list(1)
        result = rows[0] if rows else {}
        total_rows = result.get("total") or []
        total = int(total_rows[0].get("value", 0)) if total_rows else 0
        counts = {
            str(item.get("_id") or FTWilliamsFailureType.NEEDS_RETRY.value): int(item.get("value", 0))
            for item in result.get("counts") or []
        }
        records: list[FTWilliamsFailureRecord] = []
        for item in result.get("items") or []:
            review_doc = dict(item.get("review") or {})
            filing_doc = dict(item.get("filing") or {})
            if not review_doc.get("_id") or not filing_doc.get("_id"):
                continue
            review = from_mongo(review_doc, FTWilliamsReview)
            review.active_failure_type = FTWilliamsFailureType(item["effective_failure_type"])
            filing = from_mongo(filing_doc, Filing)
            records.append(FTWilliamsFailureRecord(filing=filing, review=review))
        return FTWilliamsFailurePage(total=total, counts=counts, records=records)

    async def upsert_ftwilliams_review(self, review: FTWilliamsReview) -> FTWilliamsReview:
        values = to_mongo(review)
        created_at = values.pop("created_at", review.created_at)
        values["updated_at"] = datetime.utcnow()
        doc = await self.db.ftwilliams_reviews.find_one_and_update(
            {"filing_id": review.filing_id},
            {"$set": self._mongo_safe_value(values), "$setOnInsert": {"created_at": created_at}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWilliamsReview)

    async def save_ftw_attachment_count(self, filing_id: str, status: dict) -> None:
        await self.db.ftwilliams_reviews.update_one(
            {"filing_id": filing_id}, {"$set": {"schedule_a_attachment_count": status, "updated_at": datetime.utcnow()}},
        )

    async def get_ftwilliams_schema(self, cache_key: str) -> FTWilliamsSchemaSnapshot | None:
        doc = await self.db.ftwilliams_schemas.find_one({"cache_key": cache_key})
        return from_mongo(doc, FTWilliamsSchemaSnapshot) if doc else None

    async def upsert_ftwilliams_schema(self, snapshot: FTWilliamsSchemaSnapshot) -> FTWilliamsSchemaSnapshot:
        values = to_mongo(snapshot)
        doc = await self.db.ftwilliams_schemas.find_one_and_update(
            {"cache_key": snapshot.cache_key},
            {"$set": self._mongo_safe_value(values)},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWilliamsSchemaSnapshot)

    async def get_ftwilliams_plan_mapping(
        self,
        company_employer_id: str,
        plan_number: str,
        plan_name_key: str | None = None,
    ) -> FTWilliamsPlanMapping | None:
        query: dict = {"company_employer_id": company_employer_id, "plan_number": plan_number}
        if plan_name_key:
            query["plan_name_key"] = plan_name_key
        doc = await self.db.ftwilliams_plan_mappings.find_one(query)
        return from_mongo(doc, FTWilliamsPlanMapping) if doc else None

    async def list_ftwilliams_plan_mappings(self, year: str | None = None) -> list[FTWilliamsPlanMapping]:
        query = {"year": year} if year else {}
        cursor = self.db.ftwilliams_plan_mappings.find(query).sort("updated_at", -1)
        docs = await cursor.to_list(length=None)
        return [from_mongo(doc, FTWilliamsPlanMapping) for doc in docs]

    async def upsert_ftwilliams_plan_mapping(self, mapping: FTWilliamsPlanMapping) -> FTWilliamsPlanMapping:
        values = to_mongo(mapping)
        created_at = values.pop("created_at", mapping.created_at)
        values["updated_at"] = datetime.utcnow()
        identity = {
            "company_employer_id": mapping.company_employer_id,
            "plan_number": mapping.plan_number,
            "plan_name_key": mapping.plan_name_key or "",
        }
        doc = await self.db.ftwilliams_plan_mappings.find_one_and_update(
            identity,
            {"$set": self._mongo_safe_value(values), "$setOnInsert": {"created_at": created_at}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWilliamsPlanMapping)

    async def create_extraction_job(self, job: ExtractionJob) -> ExtractionJob:
        result = await self.db.extraction_jobs.insert_one(to_mongo(job))
        job.id = str(result.inserted_id)
        return job

    async def update_extraction_job(self, job_id: str, values: dict) -> ExtractionJob | None:
        if not ObjectId.is_valid(job_id):
            return None
        values["updated_at"] = datetime.utcnow()
        # The extraction pipeline uses this as a progress checkpoint only; it
        # never consumes the updated document. Avoid a post-write read here:
        # on Atlas that read can time out after raw extraction was successfully
        # saved, causing the whole package to be needlessly retried.
        await self.db.extraction_jobs.update_one(
            {"_id": ObjectId(job_id)},
            {"$set": values},
        )
        return None

    async def list_extraction_jobs(self, filing_id: str) -> list[ExtractionJob]:
        docs = await self.db.extraction_jobs.find({"filing_id": filing_id}).sort("created_at", -1).to_list(50)
        return [from_mongo(doc, ExtractionJob) for doc in docs]

    async def add_raw_extraction(self, raw: RawExtraction) -> RawExtraction:
        result = await self.db.raw_extractions.insert_one(to_mongo(raw))
        raw.id = str(result.inserted_id)
        return raw

    async def schedule_a_extraction_stages(self, filing_id: str, job_id: str, file_name: str) -> list[dict]:
        doc = await self.db.raw_extractions.find_one(
            {"filing_id": filing_id, "job_id": job_id, "raw.file_name": file_name, "raw.document_type": "SCHEDULE_A"},
            {"raw.raw.extraction_stages": 1}, sort=[("created_at", -1)],
        )
        return _saved_extraction_stages(doc.get("raw")) if doc else []

    async def schedule_a_ocr_reads(self, filing_id: str, job_id: str, file_name: str) -> list[dict]:
        doc = await self.db.raw_extractions.find_one(
            {"filing_id": filing_id, "job_id": job_id, "raw.file_name": file_name, "raw.document_type": "SCHEDULE_A"},
            {"raw.raw.local_ocr_source_reads": 1}, sort=[("created_at", -1)],
        )
        return _saved_schedule_a_ocr_reads(doc.get("raw")) if doc else []

    async def get_sharefile_token(self) -> ShareFileOAuthToken | None:
        doc = await self.db.sharefile_tokens.find_one({"provider": "sharefile"})
        return from_mongo(doc, ShareFileOAuthToken) if doc else None

    async def upsert_sharefile_token(self, token: ShareFileOAuthToken) -> ShareFileOAuthToken:
        values = to_mongo(token)
        created_at = values.pop("created_at", token.created_at)
        values["updated_at"] = datetime.utcnow()
        doc = await self.db.sharefile_tokens.find_one_and_update(
            {"provider": "sharefile"},
            {"$set": values, "$setOnInsert": {"created_at": created_at}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, ShareFileOAuthToken)

    async def get_filing_by_sharefile_item_id(self, item_id: str) -> Filing | None:
        doc = await self.db.filings.find_one(
            {
                "$or": [
                    {"sharefile_item_id": item_id},
                    {"package_documents.sharefile_item_id": item_id},
                ]
            }
        )
        return from_mongo(doc, Filing) if doc else None

    async def list_filings_by_sharefile_item_ids(self, item_ids: set[str]) -> list[Filing]:
        if not item_ids:
            return []
        values = sorted(item_ids)
        # Intake is a read-after-write workflow: use the primary so a fresh
        # ShareFile version cannot be held behind a slow or stale secondary.
        filings = self.db.get_collection(
            "filings",
            read_preference=ReadPreference.PRIMARY,
        )
        docs = await filings.find(
            {
                "$or": [
                    {"sharefile_item_id": {"$in": values}},
                    {"package_documents.sharefile_item_id": {"$in": values}},
                ]
            }
        ).sort("created_at", -1).to_list(5000)
        return [from_mongo(doc, Filing) for doc in docs]

    async def list_waiting_sharefile_filings(self) -> list[Filing]:
        docs = await self.db.filings.find(
            {
                "intake_source": "SHAREFILE",
                "status": {"$in": ["WAITING_FOR_WORKSHEET", "WAITING_FOR_SCHEDULE_A"]},
            }
        ).sort("created_at", -1).to_list(5000)
        return [from_mongo(doc, Filing) for doc in docs]

    async def get_sharefile_file(self, item_id: str) -> dict | None:
        doc = await self.db.sharefile_file_index.find_one({"item_id": item_id})
        return self._plain_mongo_doc(doc) if doc else None

    async def upsert_sharefile_file(self, item_id: str, values: dict) -> dict:
        payload = self._mongo_safe_value(dict(values))
        payload["item_id"] = item_id
        payload["updated_at"] = datetime.utcnow()
        doc = await self.db.sharefile_file_index.find_one_and_update(
            {"item_id": item_id},
            {"$set": payload, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return self._plain_mongo_doc(doc)

    async def upsert_sharefile_files(self, records: dict[str, dict]) -> None:
        if not records:
            return
        now = datetime.utcnow()
        operations = []
        for item_id, values in records.items():
            payload = self._mongo_safe_value(dict(values))
            payload["item_id"] = item_id
            payload["updated_at"] = now
            operations.append(
                UpdateOne(
                    {"item_id": item_id},
                    {"$set": payload, "$setOnInsert": {"created_at": now}},
                    upsert=True,
                )
            )
        await self.db.sharefile_file_index.bulk_write(operations, ordered=False)

    async def mark_sharefile_file_deleted(self, item_id: str, reason: str | None = None) -> dict | None:
        doc = await self.db.sharefile_file_index.find_one_and_update(
            {"item_id": item_id},
            {
                "$set": {
                    "status": "DELETED",
                    "deleted_at": datetime.utcnow(),
                    "delete_reason": reason,
                    "updated_at": datetime.utcnow(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return self._plain_mongo_doc(doc) if doc else None

    async def list_sharefile_files(self) -> list[dict]:
        docs = await self.db.sharefile_file_index.find().to_list(10000)
        return [self._plain_mongo_doc(doc) for doc in docs]

    async def list_sharefile_files_by_item_ids(self, item_ids: set[str]) -> list[dict]:
        if not item_ids:
            return []
        values = sorted(item_ids)
        projection = {
            "item_id": 1,
            "status": 1,
            "metadata_signature": 1,
            # The ShareFile change detector intentionally ignores timestamp
            # drift when the same content version is observed again. Keep the
            # strong identity fields in this hot-path projection; without
            # them every poll/webhook comparison falls back to the timestamp-
            # bearing metadata signature and starts a duplicate extraction.
            "file_size": 1,
            "modified_at": 1,
            "version": 1,
            "hash": 1,
            "document_type": 1,
            "package_root_key": 1,
            "package_key": 1,
            "filing_id": 1,
        }
        chunks = [values[offset : offset + 500] for offset in range(0, len(values), 500)]
        semaphore = asyncio.Semaphore(8)

        async def read_chunk(chunk: list[str]) -> list[dict]:
            async with semaphore:
                docs = await self.db.sharefile_file_index.find(
                    {"item_id": {"$in": chunk}}, projection
                ).to_list(len(chunk))
                return [self._plain_mongo_doc(doc) for doc in docs]

        records: list[dict] = []
        for chunk_records in await asyncio.gather(*(read_chunk(chunk) for chunk in chunks)):
            records.extend(chunk_records)
        return records

    async def list_sharefile_files_by_package_roots(self, package_root_keys: set[str]) -> list[dict]:
        if not package_root_keys:
            return []
        docs = await self.db.sharefile_file_index.find(
            {"package_root_key": {"$in": sorted(package_root_keys)}}
        ).to_list(10000)
        return [self._plain_mongo_doc(doc) for doc in docs]

    async def list_sharefile_files_by_package_folder_ids(self, folder_ids: set[str]) -> list[dict]:
        if not folder_ids:
            return []
        docs = await self.db.sharefile_file_index.find(
            {"package_folder_id": {"$in": sorted(folder_ids)}}
        ).to_list(10000)
        return [self._plain_mongo_doc(doc) for doc in docs]

    async def list_active_sharefile_file_summaries(self) -> list[dict]:
        docs = await self.db.sharefile_file_index.find(
            {
                "status": {"$nin": ["DELETED", "IGNORED"]},
                "document_type": {"$in": ["SCHEDULE_A", "PLAN_WORKSHEET"]},
            },
            {"item_id": 1, "status": 1, "document_type": 1, "last_seen_at": 1},
        ).to_list(10000)
        return [self._plain_mongo_doc(doc) for doc in docs]

    async def get_sharefile_state(self, key: str) -> dict | None:
        doc = await self.db.sharefile_sync_state.find_one({"key": key})
        return self._plain_mongo_doc(doc) if doc else None

    async def upsert_sharefile_state(self, key: str, values: dict) -> dict:
        payload = dict(values)
        payload["key"] = key
        payload["updated_at"] = datetime.utcnow()
        doc = await self.db.sharefile_sync_state.find_one_and_update(
            {"key": key},
            {"$set": payload, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return self._plain_mongo_doc(doc)

    async def get_sharefile_suppression(self, item_id: str) -> dict | None:
        doc = await self.db.sharefile_suppressions.find_one({"item_id": item_id})
        return self._plain_mongo_doc(doc) if doc else None

    async def upsert_sharefile_suppression(self, item_id: str, values: dict) -> dict:
        payload = dict(values)
        payload["item_id"] = item_id
        payload["updated_at"] = datetime.utcnow()
        doc = await self.db.sharefile_suppressions.find_one_and_update(
            {"item_id": item_id},
            {"$set": payload, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return self._plain_mongo_doc(doc)

    async def delete_sharefile_suppression(self, item_id: str) -> bool:
        result = await self.db.sharefile_suppressions.delete_one({"item_id": item_id})
        return bool(result.deleted_count)

    async def create_ftw_client_workspace(self, workspace: FTWClientWorkspace) -> FTWClientWorkspace:
        record = workspace.model_copy(deep=True)
        result = await self.db.ftw_client_workspaces.insert_one(to_mongo_bson(record))
        record.id = str(result.inserted_id)
        return record

    async def list_ftw_client_workspaces(self) -> list[FTWClientWorkspace]:
        docs = await self.db.ftw_client_workspaces.find().sort("created_at", -1).to_list(500)
        return [from_mongo(doc, FTWClientWorkspace) for doc in docs]

    async def get_ftw_client_workspace(self, workspace_id: str) -> FTWClientWorkspace | None:
        if not ObjectId.is_valid(workspace_id):
            return None
        doc = await self.db.ftw_client_workspaces.find_one({"_id": ObjectId(workspace_id)})
        return from_mongo(doc, FTWClientWorkspace) if doc else None

    async def upsert_ftw_workspace_plan_mapping(
        self,
        mapping: FTWWorkspacePlanMapping,
    ) -> FTWWorkspacePlanMapping:
        payload = to_mongo_bson(mapping)
        payload.pop("created_at", None)
        payload["updated_at"] = datetime.utcnow()
        doc = await self.db.ftw_workspace_plan_mappings.find_one_and_update(
            {
                "workspace_id": mapping.workspace_id,
                "company_employer_id": mapping.company_employer_id,
                "plan_number": mapping.plan_number,
                "year": mapping.year,
            },
            {"$set": payload, "$setOnInsert": {"created_at": mapping.created_at}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWWorkspacePlanMapping)

    async def list_ftw_workspace_plan_mappings(
        self,
        workspace_id: str,
    ) -> list[FTWWorkspacePlanMapping]:
        docs = await self.db.ftw_workspace_plan_mappings.find(
            {"workspace_id": workspace_id}
        ).sort("updated_at", -1).to_list(500)
        return [from_mongo(doc, FTWWorkspacePlanMapping) for doc in docs]

    async def get_verified_ftw_workspace_plan_mapping(
        self,
        workspace_id: str,
        company_employer_id: str,
        plan_number: str,
        year: str,
    ) -> FTWWorkspacePlanMapping | None:
        doc = await self.db.ftw_workspace_plan_mappings.find_one(
            {
                "workspace_id": workspace_id,
                "company_employer_id": company_employer_id,
                "plan_number": plan_number,
                "year": year,
                "status": FTWWorkspacePlanMappingStatus.VERIFIED.value,
            }
        )
        return from_mongo(doc, FTWWorkspacePlanMapping) if doc else None

    async def create_ftw_local_agent_pairing_code(
        self,
        record: FTWLocalAgentPairingCode,
    ) -> FTWLocalAgentPairingCode:
        result = await self.db.ftw_local_agent_pairing_codes.insert_one(to_mongo_bson(record))
        record.id = str(result.inserted_id)
        return record

    async def consume_ftw_local_agent_pairing_code(
        self,
        code_hash: str,
        now: datetime,
    ) -> FTWLocalAgentPairingCode | None:
        doc = await self.db.ftw_local_agent_pairing_codes.find_one_and_update(
            {
                "code_hash": code_hash,
                "used_at": None,
                "expires_at": {"$gt": now},
            },
            {"$set": {"used_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentPairingCode) if doc else None

    async def create_ftw_local_agent_device(
        self,
        device: FTWLocalAgentDevice,
    ) -> FTWLocalAgentDevice:
        result = await self.db.ftw_local_agent_devices.insert_one(to_mongo_bson(device))
        device.id = str(result.inserted_id)
        return device

    async def get_ftw_local_agent_device_by_token_hash(
        self,
        token_hash: str,
    ) -> FTWLocalAgentDevice | None:
        doc = await self.db.ftw_local_agent_devices.find_one({"token_hash": token_hash})
        return from_mongo(doc, FTWLocalAgentDevice) if doc else None

    async def list_ftw_local_agent_devices(self) -> list[FTWLocalAgentDevice]:
        docs = await self.db.ftw_local_agent_devices.find().sort("created_at", -1).to_list(100)
        return [from_mongo(doc, FTWLocalAgentDevice) for doc in docs]

    async def update_ftw_local_agent_device(
        self,
        device_id: str,
        values: dict,
    ) -> FTWLocalAgentDevice | None:
        if not ObjectId.is_valid(device_id):
            return None
        updates = {key: _mongo_update_value(value) for key, value in values.items()}
        updates["updated_at"] = datetime.utcnow()
        doc = await self.db.ftw_local_agent_devices.find_one_and_update(
            {"_id": ObjectId(device_id)},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentDevice) if doc else None

    async def create_or_get_ftw_local_agent_job(
        self,
        job: FTWLocalAgentJob,
    ) -> FTWLocalAgentJob:
        doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
            {"idempotency_key": job.idempotency_key},
            {"$setOnInsert": to_mongo_bson(job)},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentJob)

    async def acquire_ftw_browser_lease(self, account, device_id, now, expires_at) -> bool:
        # The unique _id serializes browser ownership across API processes.
        key = "".join(c for c in account.casefold() if c.isalnum())
        try:
            doc = await self.db.ftw_local_agent_browser_leases.find_one_and_update(
                {"_id": key, "$or": [{"device_id": device_id}, {"expires_at": {"$lte": now}}]},
                {"$set": {"device_id": device_id, "expires_at": expires_at}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
            return bool(doc)
        except DuplicateKeyError:
            return False

    async def release_ftw_browser_lease(self, account, device_id) -> None:
        key = "".join(c for c in account.casefold() if c.isalnum())
        await self.db.ftw_local_agent_browser_leases.delete_one({"_id": key, "device_id": device_id})

    async def renew_ftw_pending_jobs(self, device, expires_at) -> None:
        scope = ({"workspace_id": device.workspace_id, "assigned_device_id": str(device.id)}
                 if device.workspace_id else {"expected_account": device.expected_account, "workspace_id": None})
        await self.db.ftw_local_agent_jobs.update_many(
            {**scope, "$or": [{"status": FTWLocalAgentJobStatus.QUEUED.value},
                              {"status": FTWLocalAgentJobStatus.ACTION_NEEDED.value, "result_state": {"$in": ["LOGIN_REQUIRED", "CURRENT_QUERY_REQUIRED", "PRIOR_OPERATION_UNCONFIRMED"]}}]},
            {"$max": {"expires_at": expires_at}},
        )

    async def release_ftw_device_job(self, device_id, job_id) -> None:
        if ObjectId.is_valid(device_id):
            await self.db.ftw_local_agent_devices.update_one(
                {"_id": ObjectId(device_id), "active_job_id": job_id},
                {"$set": {"active_job_id": None, "active_claim_expires_at": None}},
            )

    async def begin_ftw_job_verification(self, job_id) -> bool:
        if not ObjectId.is_valid(job_id):
            return False
        result = await self.db.ftw_local_agent_jobs.update_one(
            {"_id": ObjectId(job_id), "status": FTWLocalAgentJobStatus.SUBMITTED.value, "verification_started_at": None},
            {"$set": {"verification_started_at": datetime.utcnow()}},
        )
        return bool(result.modified_count)

    async def expire_ftw_agent_claims(self, account, now) -> list[FTWLocalAgentJob]:
        selector = {"expected_account": account, "status": FTWLocalAgentJobStatus.CLAIMED.value,
                    "claim_expires_at": {"$lte": now}}
        docs = await self.db.ftw_local_agent_jobs.find(selector).to_list(100)
        held = []
        for original in docs:
            doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
                {**selector, "_id": original["_id"]},
                {"$set": {"status": FTWLocalAgentJobStatus.ACTION_NEEDED.value,
                          "result_state": "UNKNOWN_OUTCOME",
                          "result_message": "The agent stopped before confirming this operation. Refresh FTW data to verify its outcome before retrying; it was not repeated.",
                          "updated_at": now}}, return_document=ReturnDocument.AFTER,
            )
            if doc:
                job = from_mongo(doc, FTWLocalAgentJob)
                held.append(job)
                await self.release_ftw_device_job(str(job.device_id), str(job.id))
        return held

    async def list_ftw_pending_agent_jobs(self, account) -> list[FTWLocalAgentJob]:
        docs = await self.db.ftw_local_agent_jobs.find({
            "expected_account": account, "status": FTWLocalAgentJobStatus.QUEUED.value,
        }).sort("created_at", 1).to_list(100)
        return [from_mongo(doc, FTWLocalAgentJob) for doc in docs]

    async def list_ftw_target_operation_history(self, account, year) -> list[FTWLocalAgentJob]:
        # Target URLs can differ in nocache/order. Compare canonical plan IDs
        # in the service, after restricting the journal to this account/year.
        docs = await self.db.ftw_local_agent_jobs.find({
            "expected_account": {"$regex": "^" + re.escape(account) + "$", "$options": "i"}, "expected_year": year,
            "$or": [{"status": {"$in": ["CLAIMED", "SUBMITTED", "VERIFIED"]}},
                    {"result_state": {"$in": ["SUBMITTED", "UNKNOWN_OUTCOME"]}},
                    {"operation_dispatched_at": {"$ne": None}},
                    {"status": "FAILED", "claimed_at": {"$ne": None}}],
        }).to_list(None)
        return [from_mongo(doc, FTWLocalAgentJob) for doc in docs]

    async def list_ftw_local_agent_jobs_for_filing(self, filing_id: str) -> list[FTWLocalAgentJob]:
        docs = await self.db.ftw_local_agent_jobs.with_options(read_preference=ReadPreference.PRIMARY).find({"filing_id": filing_id}).sort("created_at", -1).to_list(100)
        return [from_mongo(doc, FTWLocalAgentJob) for doc in docs]

    async def mark_ftw_job_dispatched(self, job_id, device_id, claim_token_hash, now) -> FTWLocalAgentJob | None:
        if not ObjectId.is_valid(job_id):
            return None
        doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
            {"_id": ObjectId(job_id), "status": "CLAIMED", "device_id": device_id,
             "claim_token_hash": claim_token_hash, "claim_expires_at": {"$gt": now}},
            {"$set": {"operation_dispatched_at": now, "preflight_retry_at": None, "updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentJob) if doc else None

    async def claim_ftw_local_agent_job(
        self,
        device_id: str,
        expected_account: str,
        claim_token_hash: str,
        now: datetime,
        claim_expires_at: datetime,
        workspace_id: str | None = None,
    ) -> FTWLocalAgentJob | None:
        # Reserve atomically against Pause and concurrent claims on this device.
        reserved = await self.db.ftw_local_agent_devices.find_one_and_update(
            {"_id": ObjectId(device_id), "pause_requested": {"$ne": True},
             "revoked_at": None, "active_job_id": None},
            {"$set": {"active_job_id": claim_token_hash, "active_claim_expires_at": claim_expires_at}},
            return_document=ReturnDocument.AFTER,
        ) if ObjectId.is_valid(device_id) else None
        if not reserved:
            return None
        scope_filter = (
            {"workspace_id": workspace_id, "assigned_device_id": device_id}
            if workspace_id
            else {"expected_account": expected_account}
        )
        doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
            {
                "expires_at": {"$gt": now},
                **scope_filter,
                "$or": [
                    {"status": FTWLocalAgentJobStatus.QUEUED.value},
                    {
                        "status": FTWLocalAgentJobStatus.ACTION_NEEDED.value,
                        "result_state": "LOGIN_REQUIRED",
                    },
                    {"status": FTWLocalAgentJobStatus.ACTION_NEEDED.value,
                     "result_state": {"$in": ["CURRENT_QUERY_REQUIRED", "PRIOR_OPERATION_UNCONFIRMED"]},
                     "preflight_retry_at": {"$lte": now}},
                ],
            },
            {
                "$set": {
                    "status": FTWLocalAgentJobStatus.CLAIMED.value,
                    "device_id": device_id,
                    "claim_token_hash": claim_token_hash,
                    "claim_expires_at": claim_expires_at,
                    "claimed_at": now,
                    "updated_at": now,
                },
                "$unset": {
                    "result_state": "",
                    "result_message": "",
                    "completed_at": "",
                },
                "$inc": {"attempts": 1},
            },
            sort=[("created_at", 1)],
            return_document=ReturnDocument.AFTER,
        )
        await self.db.ftw_local_agent_devices.update_one(
            {"_id": ObjectId(device_id), "active_job_id": claim_token_hash},
            {"$set": {"active_job_id": str(doc["_id"]) if doc else None,
                      "active_claim_expires_at": claim_expires_at if doc else None}},
        )
        return from_mongo(doc, FTWLocalAgentJob) if doc else None

    async def complete_ftw_local_agent_job(
        self,
        job_id: str,
        device_id: str,
        claim_token_hash: str,
        now: datetime,
        values: dict,
    ) -> FTWLocalAgentJob | None:
        if not ObjectId.is_valid(job_id):
            return None
        updates = {key: _mongo_update_value(value) for key, value in values.items()}
        updates["updated_at"] = datetime.utcnow()
        doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
            {
                "_id": ObjectId(job_id),
                "device_id": device_id,
                "claim_token_hash": claim_token_hash,
                "status": FTWLocalAgentJobStatus.CLAIMED.value,
                "claim_expires_at": {"$gt": now},
            },
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentJob) if doc else None

    async def get_ftw_local_agent_job(self, job_id: str) -> FTWLocalAgentJob | None:
        if not ObjectId.is_valid(job_id):
            return None
        doc = await self.db.ftw_local_agent_jobs.find_one({"_id": ObjectId(job_id)})
        return from_mongo(doc, FTWLocalAgentJob) if doc else None

    async def update_ftw_local_agent_job(
        self,
        job_id: str,
        values: dict,
    ) -> FTWLocalAgentJob | None:
        if not ObjectId.is_valid(job_id):
            return None
        updates = {key: _mongo_update_value(value) for key, value in values.items()}
        updates["updated_at"] = datetime.utcnow()
        doc = await self.db.ftw_local_agent_jobs.find_one_and_update(
            {"_id": ObjectId(job_id)},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        return from_mongo(doc, FTWLocalAgentJob) if doc else None

    def _plain_mongo_doc(self, doc: dict) -> dict:
        payload = dict(doc)
        payload["id"] = str(payload.pop("_id"))
        return payload

    def _mongo_safe_value(self, value):
        if isinstance(value, dict):
            safe = {}
            for key, item in value.items():
                safe_key = str(key).replace(".", "_")
                if safe_key.startswith("$"):
                    safe_key = "_" + safe_key[1:]
                safe[safe_key] = self._mongo_safe_value(item)
            return safe
        if isinstance(value, list):
            return [self._mongo_safe_value(item) for item in value]
        return value


class MemoryRepository(Repository):
    async def ensure_indexes(self) -> None:
        return None

    def __init__(self):
        self.automation_validation_runs: dict[str, AutomationValidationRun] = {}
        self.ftw_browser_leases: dict[str, tuple[str, datetime]] = {}
        self.ftw_automation_plan_leases: dict[str, tuple[str, datetime]] = {}
        self.filings: dict[str, Filing] = {}
        self.fields: dict[str, ExtractedField] = {}
        self.events: list[ReviewEvent] = []
        self.audit: list[AuditLog] = []
        self.jobs: dict[str, ExtractionJob] = {}
        self.raw_extractions: dict[str, RawExtraction] = {}
        self.ftwilliams_reviews: dict[str, FTWilliamsReview] = {}
        self.ftwilliams_schemas: dict[str, FTWilliamsSchemaSnapshot] = {}
        self.ftwilliams_plan_mappings: dict[tuple[str, str, str], FTWilliamsPlanMapping] = {}
        self.sharefile_files: dict[str, dict] = {}
        self.sharefile_sync_state: dict[str, dict] = {}
        self.sharefile_suppressions: dict[str, dict] = {}
        self.field_rule_versions: dict[str, FieldRule] = {}
        self.ftw_local_agent_pairing_codes: dict[str, FTWLocalAgentPairingCode] = {}
        self.ftw_client_workspaces: dict[str, FTWClientWorkspace] = {}
        self.ftw_workspace_plan_mappings: dict[str, FTWWorkspacePlanMapping] = {}
        self.ftw_local_agent_devices: dict[str, FTWLocalAgentDevice] = {}
        self.ftw_local_agent_jobs: dict[str, FTWLocalAgentJob] = {}

    async def list_field_rule_versions(self, key: str | None = None) -> list[FieldRule]:
        rules = [rule for rule in self.field_rule_versions.values() if key is None or rule.key == key]
        return sorted(rules, key=lambda item: (item.key, -item.version, -item.created_at.timestamp()))

    async def save_field_rule_version(self, rule: FieldRule) -> FieldRule:
        stored = rule.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.field_rule_versions[stored.id] = stored
        return stored.model_copy(deep=True)

    async def create_filing(self, filing: Filing) -> Filing:
        filing.id = str(uuid4())
        self.filings[filing.id] = filing
        return filing

    async def create_import_filing(self, filing: Filing, filing_id: str) -> Filing:
        stored = self.filings.setdefault(filing_id, filing.model_copy(update={'id': filing_id}, deep=True))
        if stored.import_identity_key != filing.import_identity_key:
            raise ValueError('Import identity belongs to another filing.')
        return stored.model_copy(deep=True)

    async def create_import_job(self, job: ExtractionJob, job_id: str) -> ExtractionJob:
        stored = self.jobs.setdefault(job_id, job.model_copy(update={'id': job_id}, deep=True))
        if stored.filing_id != job.filing_id:
            raise ValueError('Import job belongs to another filing.')
        return stored.model_copy(deep=True)

    async def create_source_group_filing(self, filing: Filing) -> Filing:
        from app.services.schedule_a_group_workflow import group_filing_id
        child_id=group_filing_id(filing)
        if child_id in self.filings:
            stored=self.filings[child_id]
            if stored.schedule_a_parent_filing_id!=filing.schedule_a_parent_filing_id:
                raise ValueError('Source group identity is already used by a different filing.')
            return stored.model_copy(deep=True)
        stored=filing.model_copy(update={'id':child_id},deep=True)
        self.filings[child_id]=stored
        return stored.model_copy(deep=True)

    async def list_filings(self) -> list[Filing]:
        return sorted((f for f in self.filings.values() if not f.schedule_a_parent_filing_id), key=lambda item: item.created_at, reverse=True)

    async def list_filing_package_summaries(self) -> list[Filing]:
        return [
            filing
            for filing in await self.list_filings()
            if filing.status not in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}
        ]

    async def list_dashboard_filings(self) -> list[Filing]:
        return [
            filing.model_copy(update=dashboard_sharefile_company_identity(filing.model_dump()))
            for filing in await self.list_filings()
        ]

    async def get_filing(self, filing_id: str) -> Filing | None:
        return self.filings.get(filing_id)

    async def get_validation_run(self, run_id: str) -> AutomationValidationRun | None:
        run = self.automation_validation_runs.get(run_id)
        return run.model_copy(deep=True) if run else None

    async def create_validation_run(self, run: AutomationValidationRun) -> AutomationValidationRun:
        self.automation_validation_runs.setdefault(run.run_id, run.model_copy(deep=True))
        return await self.get_validation_run(run.run_id)

    async def update_validation_run(self, run_id: str, values: dict) -> AutomationValidationRun:
        run = self.automation_validation_runs.get(run_id)
        if not run:
            raise ValueError("Validation run not found.")
        for key, value in values.items():
            if key.startswith("results."):
                run.results[key.split(".", 1)[1]] = value
            else:
                setattr(run, key, value)
        return run.model_copy(deep=True)

    async def validation_hold_for_filing(self, filing_id: str) -> str | None:
        filing=self.filings.get(filing_id)
        parent_id=filing.schedule_a_parent_filing_id if filing else None
        for run in self.automation_validation_runs.values():
            if run.suppress_writes and (filing_id in run.filing_ids or parent_id in run.filing_ids):
                return run.run_id
        return getattr(filing,'automation_validation_run_id',None) or getattr(self.filings.get(parent_id),'automation_validation_run_id',None)

    async def validation_hold_for_targets(self, targets: list[dict[str, str]]) -> str | None:
        for run in self.automation_validation_runs.values():
            if run.suppress_writes and (not targets or any(
                all(stored.get(k) == v for k, v in target.items()) for target in targets for stored in run.targets
            )):
                return run.run_id
        return None

    async def get_validation_filing(self, filing_id: str) -> Filing | None:
        filing = self.filings.get(filing_id)
        return filing.model_copy(deep=True) if filing else None

    async def bind_validation_filing(self, filing: Filing, run_id: str, lease_id: str) -> Filing | None:
        current=self.filings.get(filing.id)
        if (not current or current.automation_lease_id!=lease_id or current.s3_key!=filing.s3_key
                or current.package_documents!=filing.package_documents
                or current.status in {FilingStatus.DELETED,FilingStatus.SUPERSEDED}
                or current.automation_validation_run_id not in {None,run_id}):return None
        current.automation_validation_run_id=run_id
        current.updated_at=datetime.utcnow()
        return current.model_copy(deep=True)

    async def get_filings_by_ids(self, filing_ids: set[str]) -> list[Filing]:
        return [self.filings[filing_id] for filing_id in filing_ids if filing_id in self.filings]

    async def save_broker_review(self, filing_id: str, expected_updated_at: datetime, values: dict) -> Filing | None:
        filing = self.filings.get(filing_id)
        if not filing or filing.updated_at != expected_updated_at:
            return None
        # No await between comparison and update in the in-memory implementation.
        for key, value in values.items():
            setattr(filing, key, value)
        filing.updated_at = datetime.utcnow()
        return filing

    async def source_verification_evidence(self, filing_id: str, file_name: str, source_sha256: str) -> dict | None:
        records = sorted((item for item in self.raw_extractions.values() if item.filing_id == filing_id),
            key=lambda item: item.created_at, reverse=True)
        return next((evidence for item in records if (evidence := _source_evidence(item.raw, file_name, source_sha256)) is not None), None)

    async def save_source_verification(self, filing: Filing, fields: list[tuple[ExtractedField, ExtractedField]], values: dict, new_fields: list[ExtractedField] | None = None) -> Filing | None:
        current = self.filings.get(filing.id)
        if not current or current.updated_at != filing.updated_at or current.s3_key != filing.s3_key or current.package_documents != filing.package_documents:
            return None
        if any(self.fields.get(before.id) != before for before, after in fields):
            return None
        if any(f.filing_id==filing.id and f.mapped_rule_key==added.mapped_rule_key
                for added in new_fields or [] for f in self.fields.values()):
            return None
        # All preimages are checked before any write, without yielding.
        for before, after in fields:
            self.fields[before.id] = after.model_copy(deep=True)
        for added in new_fields or []:
            added.id=added.id or str(uuid4())
            self.fields[added.id]=added.model_copy(deep=True)
        updated = current.model_copy(update={**values, 'updated_at': datetime.utcnow()}, deep=True)
        self.filings[filing.id] = updated
        return updated

    async def update_filing(self, filing_id: str, values: dict) -> Filing | None:
        filing = self.filings.get(filing_id)
        if not filing:
            return None
        for key, value in values.items():
            setattr(filing, key, value)
        filing.updated_at = datetime.utcnow()
        return filing

    async def update_active_filing(self, filing_id: str, values: dict) -> Filing | None:
        filing = self.filings.get(filing_id)
        if not filing or filing.status in {FilingStatus.DELETED, FilingStatus.SUPERSEDED}:
            return None
        return await self.update_filing(filing_id, values)

    async def try_acquire_automation_lease(self, filing_id: str, lease_id: str, seconds: int) -> bool:
        filing = self.filings.get(filing_id)
        if not filing:
            return False
        now = datetime.utcnow()
        if (
            filing.automation_lease_id
            and filing.automation_lease_id != lease_id
            and filing.automation_lease_expires_at
            and filing.automation_lease_expires_at > now
        ):
            return False
        filing.automation_lease_id = lease_id
        filing.automation_lease_expires_at = now + timedelta(seconds=max(30, seconds))
        return True

    async def release_automation_lease(self, filing_id: str, lease_id: str) -> None:
        filing = self.filings.get(filing_id)
        if filing and filing.automation_lease_id == lease_id:
            filing.automation_lease_id = None
            filing.automation_lease_expires_at = None

    async def try_acquire_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool:
        now = datetime.utcnow()
        current = self.ftw_automation_plan_leases.get(plan_key)
        if current and current[0] != lease_id and current[1] > now:
            return False
        self.ftw_automation_plan_leases[plan_key] = (
            lease_id,
            now + timedelta(seconds=max(30, seconds)),
        )
        return True

    async def renew_ftw_plan_lease(self, plan_key: str, lease_id: str, seconds: int) -> bool:
        now = datetime.utcnow()
        current = self.ftw_automation_plan_leases.get(plan_key)
        if not current or current[0] != lease_id or current[1] <= now:
            return False
        self.ftw_automation_plan_leases[plan_key] = (lease_id, now + timedelta(seconds=max(30, seconds)))
        return True

    async def release_ftw_plan_lease(self, plan_key: str, lease_id: str) -> None:
        current = self.ftw_automation_plan_leases.get(plan_key)
        if current and current[0] == lease_id:
            self.ftw_automation_plan_leases.pop(plan_key, None)

    async def add_fields(self, fields: list[ExtractedField]) -> list[ExtractedField]:
        for field in fields:
            field.id = str(uuid4())
            self.fields[field.id] = field
        return fields

    async def replace_fields(self, filing_id: str, fields: list[ExtractedField]) -> list[ExtractedField]:
        self.fields = {key: field for key, field in self.fields.items() if field.filing_id != filing_id}
        return await self.add_fields(fields)

    async def replace_import_fields(self, filing_id, fields, previous):
        for before in previous:
            current = self.fields.get(before.id)
            if not current or current.updated_at != before.updated_at or current.decision_revision != before.decision_revision:
                raise ValueError('A reviewer choice changed while extraction was finishing; refresh before retrying.')
        self.fields = {key: field for key, field in self.fields.items() if field.filing_id != filing_id}
        for field in fields:
            field.id = field.id or str(uuid4())
            self.fields[field.id] = field.model_copy(deep=True)
        return fields

    async def clear_import_processing(self, filing_id, token, replacement=None):
        filing = self.filings.get(filing_id)
        if filing and filing.import_reprocessing_job_id == token:
            filing.import_reprocessing_job_id = replacement

    async def list_fields(self, filing_id: str) -> list[ExtractedField]:
        return [field for field in self.fields.values() if field.filing_id == filing_id]

    async def update_field(
        self,
        filing_id: str,
        field_id: str,
        proposed_value: str,
        *,
        status: ExtractedFieldStatus = ExtractedFieldStatus.EDITED,
        status_reason: str | None = None,
        confidence: float | None = None,
        keep_current_context: str | None = None,
        expected_unproposed_value: str | None = None,
        expected_status_reason: str | None = None,
        verified_evidence: SourceEvidence | None = None,
        expected_field: ExtractedField | None = None,
    ) -> ExtractedField | None:
        field = self.fields.get(field_id)
        from app.services.decision_context import active_decision
        command=active_decision.get()
        if field and command and command['field_id']==field_id:
            if field.pending_decision_id!=command['operation_id'] or field.decision_revision!=command['revision']:
                return None
            if field.applied_decision_id!=command['operation_id']:
                from app.services.field_decisions import field_binding
                if field_binding(field)!=command['field_binding']:return None
        if not field or field.filing_id != filing_id:
            return None
        if expected_field is not None and (
            expected_field.id != field_id or expected_field.filing_id != filing_id
            or any(getattr(field, key) != getattr(expected_field, key)
                   for key in ('updated_at','value','proposed_value','status','page','source_text'))
        ):
            return None
        if expected_unproposed_value is not None and (
            field.value != expected_unproposed_value or field.proposed_value or field.status != ExtractedFieldStatus.LOW_CONFIDENCE
        ):
            return None
        if expected_status_reason is not None and field.status_reason != expected_status_reason:
            return None
        field.applied_decision_id=command['operation_id'] if command and command['field_id']==field_id else None
        field.proposed_value = proposed_value
        field.keep_current_context = keep_current_context
        field.status = status
        if status_reason is not None:
            field.status_reason = status_reason
        if confidence is not None:
            field.confidence = confidence
        if verified_evidence is not None:
            field.page, field.source_text = verified_evidence.page, verified_evidence.source_text
        field.updated_at = datetime.utcnow()
        return field

    async def correct_extracted_value(self, field: ExtractedField, value: str, evidence: SourceEvidence, reason: str) -> ExtractedField | None:
        stored = self.fields.get(field.id)
        if not stored or (stored.filing_id, stored.updated_at, stored.value, stored.proposed_value, stored.status) != (
            field.filing_id, field.updated_at, field.value, field.proposed_value, field.status,
        ):
            return None
        updated = stored.model_copy(update={"value": value, "proposed_value": value, "page": evidence.page,
            "source_text": evidence.source_text, "status_reason": reason, "updated_at": datetime.utcnow()})
        self.fields[field.id] = updated
        return updated

    async def add_event(self, event: ReviewEvent) -> ReviewEvent:
        event.id = str(uuid4())
        self.events.append(event)
        return event

    async def list_events(self, filing_id: str) -> list[ReviewEvent]:
        return [event for event in self.events if event.filing_id == filing_id]

    async def add_audit(self, audit: AuditLog) -> None:
        audit.id = str(uuid4())
        self.audit.append(audit)

    async def list_audit_logs(self, filing_id: str) -> list[AuditLog]:
        return [audit for audit in self.audit if audit.filing_id == filing_id]

    async def list_ftwilliams_audit_logs(self, since: datetime, limit: int = 100) -> list[AuditLog]:
        logs = [
            audit
            for audit in self.audit
            if audit.event in FTWILLIAMS_HISTORY_EVENTS and audit.filing_id and audit.created_at >= since
        ]
        return sorted(logs, key=lambda item: item.created_at, reverse=True)[:limit]

    async def list_latest_ftwilliams_failure_audits(self, filing_ids: set[str]) -> list[AuditLog]:
        latest: dict[str, AuditLog] = {}
        for audit in self.audit:
            if audit.event not in {"FTWILLIAMS_UPDATE_FAILED", "FTWILLIAMS_UPDATE_UNKNOWN"} or not audit.filing_id or audit.filing_id not in filing_ids:
                continue
            current = latest.get(audit.filing_id)
            if current is None or audit.created_at > current.created_at:
                latest[audit.filing_id] = audit
        return list(latest.values())

    async def list_unresolved_ftwilliams_failure_audits(self) -> list[AuditLog]:
        latest: dict[str, AuditLog] = {}
        for audit in self.audit:
            if audit.event not in FTWILLIAMS_FAILURE_LIFECYCLE_EVENTS or not audit.filing_id:
                continue
            current = latest.get(audit.filing_id)
            if current is None or audit.created_at >= current.created_at:
                latest[audit.filing_id] = audit
        unresolved = [
            audit
            for audit in latest.values()
            if audit.event in {"FTWILLIAMS_UPDATE_FAILED", "FTWILLIAMS_UPDATE_UNKNOWN"}
        ]
        return sorted(unresolved, key=lambda item: item.created_at, reverse=True)[:100]

    async def get_ftwilliams_review(self, filing_id: str) -> FTWilliamsReview | None:
        return self.ftwilliams_reviews.get(filing_id)

    async def get_ftwilliams_schema(self, cache_key: str) -> FTWilliamsSchemaSnapshot | None:
        snapshot = self.ftwilliams_schemas.get(cache_key)
        return snapshot.model_copy(deep=True) if snapshot else None

    async def upsert_ftwilliams_schema(self, snapshot: FTWilliamsSchemaSnapshot) -> FTWilliamsSchemaSnapshot:
        stored = snapshot.model_copy(deep=True)
        self.ftwilliams_schemas[snapshot.cache_key] = stored
        return stored.model_copy(deep=True)

    async def get_ftwilliams_reviews_by_filing_ids(self, filing_ids: set[str]) -> list[FTWilliamsReview]:
        return [self.ftwilliams_reviews[filing_id] for filing_id in filing_ids if filing_id in self.ftwilliams_reviews]

    async def list_failed_ftwilliams_reviews(self) -> list[FTWilliamsReview]:
        return sorted(
            (
                review
                for review in self.ftwilliams_reviews.values()
                if review.active_failure
                or (
                    review.failure_dismissed_at is None
                    and review.status.value in {"UPDATE_FAILED", "UPDATE_UNKNOWN"}
                )
            ),
            key=lambda item: item.updated_at,
            reverse=True,
        )

    async def query_ftwilliams_failures(
        self,
        *,
        page: int,
        page_size: int,
        search: str = "",
        failure_type: FTWilliamsFailureType | None = None,
        failed_since: datetime | None = None,
    ) -> FTWilliamsFailurePage:
        active = {review.filing_id: review for review in await self.list_failed_ftwilliams_reviews()}
        legacy_audits = {
            audit.filing_id: audit
            for audit in await self.list_unresolved_ftwilliams_failure_audits()
            if audit.filing_id
        }
        records: list[FTWilliamsFailureRecord] = []
        needle = search.strip().lower()
        for filing_id in set(active) | set(legacy_audits):
            review = active.get(filing_id) or self.ftwilliams_reviews.get(filing_id)
            filing = self.filings.get(filing_id)
            failed_audit = legacy_audits.get(filing_id)
            if not review or not filing or filing.status in {FilingStatus.SUPERSEDED, FilingStatus.DELETED}:
                continue
            failed_at = review.active_failure_at or (failed_audit.created_at if failed_audit else review.updated_at)
            if failed_since and failed_at < failed_since:
                continue
            classified = classify_ftwilliams_failure(review, failed_audit)
            lookup = review.plan_lookup
            haystack = " ".join(
                str(value or "")
                for value in (
                    filing.file_name,
                    failure_reason(review, failed_audit),
                    lookup.plan_name if lookup else None,
                    lookup.sponsor_name if lookup else None,
                    lookup.company_employer_id if lookup else None,
                    lookup.plan_number if lookup else None,
                    review.ftw_customer_id,
                    review.ftw_plan_id,
                    review.year,
                    classified.value,
                )
            ).lower()
            if needle and needle not in haystack:
                continue
            review.active_failure_type = classified
            records.append(FTWilliamsFailureRecord(filing=filing, review=review, failed_audit=failed_audit))

        records.sort(
            key=lambda item: item.review.active_failure_at
            or (item.failed_audit.created_at if item.failed_audit else item.review.updated_at),
            reverse=True,
        )
        counts: dict[str, int] = {}
        for record in records:
            key = classify_ftwilliams_failure(record.review, record.failed_audit).value
            counts[key] = counts.get(key, 0) + 1
        if failure_type:
            records = [record for record in records if record.review.active_failure_type == failure_type]
        total = len(records)
        offset = max(0, (page - 1) * page_size)
        return FTWilliamsFailurePage(
            total=total,
            counts=counts,
            records=records[offset : offset + page_size],
        )

    async def upsert_ftwilliams_review(self, review: FTWilliamsReview) -> FTWilliamsReview:
        existing = self.ftwilliams_reviews.get(review.filing_id)
        review.id = existing.id if existing and existing.id else review.id or str(uuid4())
        review.created_at = existing.created_at if existing else review.created_at
        review.updated_at = datetime.utcnow()
        self.ftwilliams_reviews[review.filing_id] = review
        return review

    async def save_ftw_attachment_count(self, filing_id: str, status: dict) -> None:
        from app.models import FTWAttachmentCountStatus
        review = self.ftwilliams_reviews.get(filing_id)
        if review:
            review.schedule_a_attachment_count = FTWAttachmentCountStatus(**status)
            review.updated_at = datetime.utcnow()

    async def get_ftwilliams_plan_mapping(
        self,
        company_employer_id: str,
        plan_number: str,
        plan_name_key: str | None = None,
    ) -> FTWilliamsPlanMapping | None:
        if plan_name_key is not None:
            return self.ftwilliams_plan_mappings.get((company_employer_id, plan_number, plan_name_key))
        return next(
            (
                mapping
                for (employer_id, number, _name), mapping in self.ftwilliams_plan_mappings.items()
                if employer_id == company_employer_id and number == plan_number
            ),
            None,
        )

    async def list_ftwilliams_plan_mappings(self, year: str | None = None) -> list[FTWilliamsPlanMapping]:
        mappings = [
            mapping
            for mapping in self.ftwilliams_plan_mappings.values()
            if year is None or mapping.year == year
        ]
        return sorted(mappings, key=lambda item: item.updated_at, reverse=True)

    async def upsert_ftwilliams_plan_mapping(self, mapping: FTWilliamsPlanMapping) -> FTWilliamsPlanMapping:
        key = (mapping.company_employer_id, mapping.plan_number, mapping.plan_name_key or "")
        existing = self.ftwilliams_plan_mappings.get(key)
        mapping.id = existing.id if existing and existing.id else mapping.id or str(uuid4())
        mapping.created_at = existing.created_at if existing else mapping.created_at
        mapping.updated_at = datetime.utcnow()
        self.ftwilliams_plan_mappings[key] = mapping
        return mapping

    async def create_extraction_job(self, job: ExtractionJob) -> ExtractionJob:
        job.id = str(uuid4())
        self.jobs[job.id] = job
        return job

    async def update_extraction_job(self, job_id: str, values: dict) -> ExtractionJob | None:
        job = self.jobs.get(job_id)
        if not job:
            return None
        for key, value in values.items():
            setattr(job, key, value)
        job.updated_at = datetime.utcnow()
        return job

    async def list_extraction_jobs(self, filing_id: str) -> list[ExtractionJob]:
        return [job for job in self.jobs.values() if job.filing_id == filing_id]

    async def add_raw_extraction(self, raw: RawExtraction) -> RawExtraction:
        raw.id = str(uuid4())
        self.raw_extractions[raw.id] = raw
        return raw

    async def schedule_a_extraction_stages(self, filing_id: str, job_id: str, file_name: str) -> list[dict]:
        record = max((item for item in self.raw_extractions.values() if item.filing_id == filing_id
            and item.job_id == job_id and isinstance(item.raw, dict)
            and item.raw.get("file_name") == file_name and item.raw.get("document_type") == "SCHEDULE_A"),
            key=lambda item: item.created_at, default=None)
        return _saved_extraction_stages(record.raw) if record else []

    async def schedule_a_ocr_reads(self, filing_id: str, job_id: str, file_name: str) -> list[dict]:
        record = max((item for item in self.raw_extractions.values() if item.filing_id == filing_id
            and item.job_id == job_id and isinstance(item.raw, dict)
            and item.raw.get("file_name") == file_name and item.raw.get("document_type") == "SCHEDULE_A"),
            key=lambda item: item.created_at, default=None)
        return _saved_schedule_a_ocr_reads(record.raw) if record else []

    async def get_sharefile_token(self) -> ShareFileOAuthToken | None:
        return getattr(self, "sharefile_token", None)

    async def upsert_sharefile_token(self, token: ShareFileOAuthToken) -> ShareFileOAuthToken:
        token.id = token.id or str(uuid4())
        token.updated_at = datetime.utcnow()
        self.sharefile_token = token
        return token

    async def get_filing_by_sharefile_item_id(self, item_id: str) -> Filing | None:
        return next(
            (
                filing
                for filing in self.filings.values()
                if filing.sharefile_item_id == item_id
                or any(str(document.get("sharefile_item_id")) == item_id for document in filing.package_documents)
            ),
            None,
        )

    async def list_filings_by_sharefile_item_ids(self, item_ids: set[str]) -> list[Filing]:
        if not item_ids:
            return []
        return [
            filing
            for filing in self.filings.values()
            if str(filing.sharefile_item_id or "") in item_ids
            or any(str(document.get("sharefile_item_id") or "") in item_ids for document in filing.package_documents)
        ]

    async def list_waiting_sharefile_filings(self) -> list[Filing]:
        return [
            filing
            for filing in self.filings.values()
            if filing.intake_source == "SHAREFILE"
            and filing.status.value in {"WAITING_FOR_WORKSHEET", "WAITING_FOR_SCHEDULE_A"}
        ]

    async def get_sharefile_file(self, item_id: str) -> dict | None:
        return self.sharefile_files.get(item_id)

    async def upsert_sharefile_file(self, item_id: str, values: dict) -> dict:
        now = datetime.utcnow()
        existing = self.sharefile_files.get(item_id, {})
        record = {
            **existing,
            **values,
            "id": existing.get("id") or str(uuid4()),
            "item_id": item_id,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }
        self.sharefile_files[item_id] = record
        return record

    async def upsert_sharefile_files(self, records: dict[str, dict]) -> None:
        now = datetime.utcnow()
        for item_id, values in records.items():
            existing = self.sharefile_files.get(item_id, {})
            self.sharefile_files[item_id] = {
                **existing,
                **values,
                "id": existing.get("id") or str(uuid4()),
                "item_id": item_id,
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
            }

    async def mark_sharefile_file_deleted(self, item_id: str, reason: str | None = None) -> dict | None:
        record = self.sharefile_files.get(item_id)
        if not record:
            return None
        record.update(
            {
                "status": "DELETED",
                "deleted_at": datetime.utcnow(),
                "delete_reason": reason,
                "updated_at": datetime.utcnow(),
            }
        )
        return record

    async def list_sharefile_files(self) -> list[dict]:
        return list(self.sharefile_files.values())

    async def list_sharefile_files_by_item_ids(self, item_ids: set[str]) -> list[dict]:
        if not item_ids:
            return []
        return [
            record
            for item_id, record in self.sharefile_files.items()
            if str(item_id) in item_ids
        ]

    async def list_sharefile_files_by_package_roots(self, package_root_keys: set[str]) -> list[dict]:
        if not package_root_keys:
            return []
        return [
            record
            for record in self.sharefile_files.values()
            if str(record.get("package_root_key") or "") in package_root_keys
        ]

    async def list_sharefile_files_by_package_folder_ids(self, folder_ids: set[str]) -> list[dict]:
        return [record for record in self.sharefile_files.values()
                if str(record.get("package_folder_id") or "") in folder_ids]

    async def list_active_sharefile_file_summaries(self) -> list[dict]:
        return [
            {
                "id": record.get("id"),
                "item_id": record.get("item_id"),
                "status": record.get("status"),
                "document_type": record.get("document_type"),
                "last_seen_at": record.get("last_seen_at"),
            }
            for record in self.sharefile_files.values()
            if record.get("status") not in {"DELETED", "IGNORED"}
            and record.get("document_type") in {"SCHEDULE_A", "PLAN_WORKSHEET"}
        ]

    async def get_sharefile_state(self, key: str) -> dict | None:
        return self.sharefile_sync_state.get(key)

    async def upsert_sharefile_state(self, key: str, values: dict) -> dict:
        now = datetime.utcnow()
        existing = self.sharefile_sync_state.get(key, {})
        record = {
            **existing,
            **values,
            "id": existing.get("id") or str(uuid4()),
            "key": key,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }
        self.sharefile_sync_state[key] = record
        return record

    async def get_sharefile_suppression(self, item_id: str) -> dict | None:
        record = self.sharefile_suppressions.get(item_id)
        return dict(record) if record else None

    async def upsert_sharefile_suppression(self, item_id: str, values: dict) -> dict:
        now = datetime.utcnow()
        record = {
            **self.sharefile_suppressions.get(item_id, {}),
            **values,
            "item_id": item_id,
            "updated_at": now,
        }
        record.setdefault("created_at", now)
        record.setdefault("id", str(uuid4()))
        self.sharefile_suppressions[item_id] = record
        return dict(record)

    async def delete_sharefile_suppression(self, item_id: str) -> bool:
        return self.sharefile_suppressions.pop(item_id, None) is not None

    async def create_ftw_client_workspace(self, workspace: FTWClientWorkspace) -> FTWClientWorkspace:
        stored = workspace.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.ftw_client_workspaces[stored.id] = stored
        return stored.model_copy(deep=True)

    async def list_ftw_client_workspaces(self) -> list[FTWClientWorkspace]:
        return [
            item.model_copy(deep=True)
            for item in sorted(self.ftw_client_workspaces.values(), key=lambda value: value.created_at, reverse=True)
        ]

    async def get_ftw_client_workspace(self, workspace_id: str) -> FTWClientWorkspace | None:
        workspace = self.ftw_client_workspaces.get(workspace_id)
        return workspace.model_copy(deep=True) if workspace else None

    async def upsert_ftw_workspace_plan_mapping(
        self,
        mapping: FTWWorkspacePlanMapping,
    ) -> FTWWorkspacePlanMapping:
        for existing in self.ftw_workspace_plan_mappings.values():
            if (
                existing.workspace_id == mapping.workspace_id
                and existing.company_employer_id == mapping.company_employer_id
                and existing.plan_number == mapping.plan_number
                and existing.year == mapping.year
            ):
                stored = mapping.model_copy(deep=True)
                stored.id = existing.id
                stored.created_at = existing.created_at
                stored.updated_at = datetime.utcnow()
                self.ftw_workspace_plan_mappings[str(stored.id)] = stored
                return stored.model_copy(deep=True)
        stored = mapping.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.ftw_workspace_plan_mappings[stored.id] = stored
        return stored.model_copy(deep=True)

    async def list_ftw_workspace_plan_mappings(
        self,
        workspace_id: str,
    ) -> list[FTWWorkspacePlanMapping]:
        return [
            item.model_copy(deep=True)
            for item in sorted(
                (value for value in self.ftw_workspace_plan_mappings.values() if value.workspace_id == workspace_id),
                key=lambda value: value.updated_at,
                reverse=True,
            )
        ]

    async def get_verified_ftw_workspace_plan_mapping(
        self,
        workspace_id: str,
        company_employer_id: str,
        plan_number: str,
        year: str,
    ) -> FTWWorkspacePlanMapping | None:
        for mapping in self.ftw_workspace_plan_mappings.values():
            if (
                mapping.workspace_id == workspace_id
                and mapping.company_employer_id == company_employer_id
                and mapping.plan_number == plan_number
                and mapping.year == year
                and mapping.status == FTWWorkspacePlanMappingStatus.VERIFIED
            ):
                return mapping.model_copy(deep=True)
        return None

    async def create_ftw_local_agent_pairing_code(
        self,
        record: FTWLocalAgentPairingCode,
    ) -> FTWLocalAgentPairingCode:
        stored = record.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.ftw_local_agent_pairing_codes[stored.id] = stored
        return stored.model_copy(deep=True)

    async def consume_ftw_local_agent_pairing_code(
        self,
        code_hash: str,
        now: datetime,
    ) -> FTWLocalAgentPairingCode | None:
        for record in self.ftw_local_agent_pairing_codes.values():
            if record.code_hash == code_hash and record.used_at is None and record.expires_at > now:
                record.used_at = now
                return record.model_copy(deep=True)
        return None

    async def create_ftw_local_agent_device(
        self,
        device: FTWLocalAgentDevice,
    ) -> FTWLocalAgentDevice:
        stored = device.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.ftw_local_agent_devices[stored.id] = stored
        return stored.model_copy(deep=True)

    async def get_ftw_local_agent_device_by_token_hash(
        self,
        token_hash: str,
    ) -> FTWLocalAgentDevice | None:
        for device in self.ftw_local_agent_devices.values():
            if device.token_hash == token_hash:
                return device.model_copy(deep=True)
        return None

    async def list_ftw_local_agent_devices(self) -> list[FTWLocalAgentDevice]:
        return [
            item.model_copy(deep=True)
            for item in sorted(
                self.ftw_local_agent_devices.values(),
                key=lambda value: value.created_at,
                reverse=True,
            )
        ]

    async def update_ftw_local_agent_device(
        self,
        device_id: str,
        values: dict,
    ) -> FTWLocalAgentDevice | None:
        device = self.ftw_local_agent_devices.get(device_id)
        if not device:
            return None
        for key, value in values.items():
            setattr(device, key, value)
        device.updated_at = datetime.utcnow()
        return device.model_copy(deep=True)

    async def create_or_get_ftw_local_agent_job(
        self,
        job: FTWLocalAgentJob,
    ) -> FTWLocalAgentJob:
        for existing in self.ftw_local_agent_jobs.values():
            if existing.idempotency_key == job.idempotency_key:
                return existing.model_copy(deep=True)
        stored = job.model_copy(deep=True)
        stored.id = stored.id or str(uuid4())
        self.ftw_local_agent_jobs[stored.id] = stored
        return stored.model_copy(deep=True)

    async def acquire_ftw_browser_lease(self, account, device_id, now, expires_at) -> bool:
        key = "".join(c for c in account.casefold() if c.isalnum())
        existing = self.ftw_browser_leases.get(key)
        if existing and existing[0] != device_id and existing[1] > now:
            return False
        self.ftw_browser_leases[key] = (device_id, expires_at)
        return True

    async def release_ftw_browser_lease(self, account, device_id) -> None:
        key = "".join(c for c in account.casefold() if c.isalnum())
        if self.ftw_browser_leases.get(key, (None,))[0] == device_id:
            self.ftw_browser_leases.pop(key, None)

    async def renew_ftw_pending_jobs(self, device, expires_at) -> None:
        for job in self.ftw_local_agent_jobs.values():
            matches = (job.workspace_id == device.workspace_id and job.assigned_device_id == str(device.id)
                       if device.workspace_id else not job.workspace_id and job.expected_account == device.expected_account)
            pending = job.status == FTWLocalAgentJobStatus.QUEUED or (
                job.status == FTWLocalAgentJobStatus.ACTION_NEEDED and job.result_state in {"LOGIN_REQUIRED", "CURRENT_QUERY_REQUIRED", "PRIOR_OPERATION_UNCONFIRMED"}
            )
            if matches and pending:
                job.expires_at = max(job.expires_at, expires_at)

    async def release_ftw_device_job(self, device_id, job_id) -> None:
        device = self.ftw_local_agent_devices.get(device_id)
        if device and device.active_job_id == job_id:
            device.active_job_id = None
            device.active_claim_expires_at = None

    async def begin_ftw_job_verification(self, job_id) -> bool:
        job = self.ftw_local_agent_jobs.get(job_id)
        if not job or job.status != FTWLocalAgentJobStatus.SUBMITTED or job.verification_started_at:
            return False
        job.verification_started_at = datetime.utcnow()
        return True

    async def expire_ftw_agent_claims(self, account, now) -> list[FTWLocalAgentJob]:
        held = []
        for job in self.ftw_local_agent_jobs.values():
            if (job.expected_account == account and job.status == FTWLocalAgentJobStatus.CLAIMED
                    and job.claim_expires_at and job.claim_expires_at <= now):
                job.status = FTWLocalAgentJobStatus.ACTION_NEEDED
                job.result_state = "UNKNOWN_OUTCOME"
                job.result_message = "The agent stopped before confirming this operation. Refresh FTW data to verify its outcome before retrying; it was not repeated."
                job.updated_at = now
                await self.release_ftw_device_job(str(job.device_id), str(job.id))
                held.append(job.model_copy(deep=True))
        return held

    async def list_ftw_pending_agent_jobs(self, account) -> list[FTWLocalAgentJob]:
        return [job.model_copy(deep=True) for job in sorted(self.ftw_local_agent_jobs.values(), key=lambda j: j.created_at)
                if job.expected_account == account and job.status == FTWLocalAgentJobStatus.QUEUED]

    async def list_ftw_target_operation_history(self, account, year) -> list[FTWLocalAgentJob]:
        return [job.model_copy(deep=True) for job in self.ftw_local_agent_jobs.values()
                if job.expected_account.casefold() == account.casefold() and job.expected_year == year
                and (job.status in {FTWLocalAgentJobStatus.CLAIMED, FTWLocalAgentJobStatus.SUBMITTED, FTWLocalAgentJobStatus.VERIFIED}
                     or job.result_state in {"SUBMITTED", "UNKNOWN_OUTCOME"}
                     or job.operation_dispatched_at is not None
                     or (job.status == FTWLocalAgentJobStatus.FAILED and job.claimed_at is not None))]

    async def list_ftw_local_agent_jobs_for_filing(self, filing_id: str) -> list[FTWLocalAgentJob]:
        return [job.model_copy(deep=True) for job in sorted(
            self.ftw_local_agent_jobs.values(),
            key=lambda item: item.created_at,
            reverse=True,
        ) if job.filing_id == filing_id]

    async def mark_ftw_job_dispatched(self, job_id, device_id, claim_token_hash, now) -> FTWLocalAgentJob | None:
        job = self.ftw_local_agent_jobs.get(job_id)
        if (not job or job.status != FTWLocalAgentJobStatus.CLAIMED or job.device_id != device_id
                or job.claim_token_hash != claim_token_hash or not job.claim_expires_at or job.claim_expires_at <= now):
            return None
        job.operation_dispatched_at = now
        job.preflight_retry_at = None
        job.updated_at = now
        return job.model_copy(deep=True)

    async def claim_ftw_local_agent_job(
        self,
        device_id: str,
        expected_account: str,
        claim_token_hash: str,
        now: datetime,
        claim_expires_at: datetime,
        workspace_id: str | None = None,
    ) -> FTWLocalAgentJob | None:
        device = self.ftw_local_agent_devices.get(device_id)
        if not device or device.pause_requested or device.revoked_at or device.active_job_id:
            return None
        candidates = sorted(self.ftw_local_agent_jobs.values(), key=lambda value: value.created_at)
        for job in candidates:
            available = job.status == FTWLocalAgentJobStatus.QUEUED or (
                job.status == FTWLocalAgentJobStatus.ACTION_NEEDED
                and (job.result_state == "LOGIN_REQUIRED" or (
                    job.result_state in {"CURRENT_QUERY_REQUIRED", "PRIOR_OPERATION_UNCONFIRMED"}
                    and job.preflight_retry_at is not None and job.preflight_retry_at <= now))
            )
            legacy_scope_matches = not workspace_id and job.expected_account == expected_account
            workspace_scope_matches = bool(
                workspace_id
                and job.workspace_id == workspace_id
                and job.assigned_device_id == device_id
            )
            if not available or job.expires_at <= now or not (legacy_scope_matches or workspace_scope_matches):
                continue
            job.status = FTWLocalAgentJobStatus.CLAIMED
            job.device_id = device_id
            job.claim_token_hash = claim_token_hash
            job.claim_expires_at = claim_expires_at
            job.claimed_at = now
            job.result_state = None
            job.result_message = None
            job.completed_at = None
            job.attempts += 1
            job.updated_at = now
            device.active_job_id = str(job.id)
            device.active_claim_expires_at = claim_expires_at
            return job.model_copy(deep=True)
        return None

    async def complete_ftw_local_agent_job(
        self,
        job_id: str,
        device_id: str,
        claim_token_hash: str,
        now: datetime,
        values: dict,
    ) -> FTWLocalAgentJob | None:
        job = self.ftw_local_agent_jobs.get(job_id)
        if (
            not job
            or job.device_id != device_id
            or job.claim_token_hash != claim_token_hash
            or job.status != FTWLocalAgentJobStatus.CLAIMED
            or job.claim_expires_at is None
            or job.claim_expires_at <= now
        ):
            return None
        for key, value in values.items():
            setattr(job, key, value)
        job.updated_at = datetime.utcnow()
        return job.model_copy(deep=True)

    async def get_ftw_local_agent_job(self, job_id: str) -> FTWLocalAgentJob | None:
        job = self.ftw_local_agent_jobs.get(job_id)
        return job.model_copy(deep=True) if job else None

    async def update_ftw_local_agent_job(
        self,
        job_id: str,
        values: dict,
    ) -> FTWLocalAgentJob | None:
        job = self.ftw_local_agent_jobs.get(job_id)
        if not job:
            return None
        for key, value in values.items():
            setattr(job, key, value)
        job.updated_at = datetime.utcnow()
        return job.model_copy(deep=True)


_repository: Repository | None = None


def get_repository() -> Repository:
    global _repository
    if _repository:
        return _repository
    settings = get_settings()
    if settings.is_production and not settings.mongodb_uri:
        raise RuntimeError("MONGODB_URI is required in production; in-memory storage is disabled.")
    _repository = MongoRepository(settings.mongodb_uri) if settings.mongodb_uri else MemoryRepository()
    return _repository


def reset_repository() -> None:
    """Discard the pool for new requests without breaking in-flight users."""
    global _repository
    _repository = None


T = TypeVar("T")


async def retry_repository_read(operation: Callable[[Repository], Awaitable[T]]) -> T:
    """Retry one idempotent repository read with a fresh connection pool."""
    try:
        return await operation(get_repository())
    except PyMongoError:
        reset_repository()
        return await operation(get_repository())


FTWILLIAMS_HISTORY_EVENTS = {
    "FTWILLIAMS_REVIEW_PREPARED",
    "FTWILLIAMS_MANUAL_MATCH_SAVED",
    "FTWILLIAMS_SCHEDULE_A_MATCH_SELECTED",
    "FTWILLIAMS_UPDATE_SENT",
    "FTWILLIAMS_UPDATE_FAILED",
    "FTWILLIAMS_UPDATE_UNKNOWN",
    "FTWILLIAMS_UPDATE_FAILURE_DISMISSED",
    "FTWILLIAMS_UPDATE_FAILURE_RESOLVED",
}

FTWILLIAMS_FAILURE_LIFECYCLE_EVENTS = {
    "FTWILLIAMS_UPDATE_FAILED",
    "FTWILLIAMS_UPDATE_UNKNOWN",
    "FTWILLIAMS_UPDATE_SENT",
    "FTWILLIAMS_UPDATE_FAILURE_DISMISSED",
    "FTWILLIAMS_UPDATE_FAILURE_RESOLVED",
}
