from datetime import datetime
from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field, field_serializer, field_validator

from app.ftw_credentials import replace_ftw_xml_key


class FilingStatus(str, Enum):
    QUEUED = "QUEUED"
    UPLOADED = "UPLOADED"
    EXTRACTING = "EXTRACTING"
    EXTRACTED = "EXTRACTED"
    MAPPED = "MAPPED"
    QUERYING_FTW_CURRENT = "QUERYING_FTW_CURRENT"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    READY_FOR_APPROVAL = "READY_FOR_APPROVAL"
    WAITING_FOR_WORKSHEET = "WAITING_FOR_WORKSHEET"
    WAITING_FOR_SCHEDULE_A = "WAITING_FOR_SCHEDULE_A"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"
    DELETED = "DELETED"


class ExtractionJobStatus(str, Enum):
    QUEUED = "QUEUED"
    SENT_TO_GROUNDX = "SENT_TO_GROUNDX"
    EXTRACTING = "EXTRACTING"
    RAW_EXTRACTION_SAVED = "RAW_EXTRACTION_SAVED"
    MAPPING = "MAPPING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class FieldPriority(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    IGNORE = "IGNORE"


class FieldRuleStatus(str, Enum):
    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"
    DISABLED = "DISABLED"
    SUPERSEDED = "SUPERSEDED"


class FieldRuleApplicability(str, Enum):
    BOTH = "BOTH"
    EXPERIENCE = "EXPERIENCE"
    NONEXPERIENCE = "NONEXPERIENCE"
    FORM_5500 = "FORM_5500"


class FieldRuleMappingMode(str, Enum):
    FTW_MAPPED = "FTW_MAPPED"
    EXTRACTION_ONLY = "EXTRACTION_ONLY"


class FieldRuleCardinality(str, Enum):
    SCALAR = "SCALAR"
    REPEATING_ROW = "REPEATING_ROW"


class DocumentType(str, Enum):
    SCHEDULE_A = "SCHEDULE_A"
    PLAN_WORKSHEET = "PLAN_WORKSHEET"
    UNKNOWN = "UNKNOWN"


class FormType(str, Enum):
    SCHEDULE_A = "SCHEDULE_A"
    FORM_5500 = "FORM_5500"


class ExtractedFieldStatus(str, Enum):
    MATCHED = "MATCHED"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    MISSING = "MISSING"
    UNMAPPED = "UNMAPPED"
    IGNORED = "IGNORED"
    EDITED = "EDITED"


class FTWilliamsReviewStatus(str, Enum):
    PREVIEW_READY = "PREVIEW_READY"
    CURRENT_QUERIED = "CURRENT_QUERIED"
    BRING_FORWARD_REQUIRED = "BRING_FORWARD_REQUIRED"
    UPDATE_READY = "UPDATE_READY"
    UPDATE_SENT = "UPDATE_SENT"
    UPDATE_FAILED = "UPDATE_FAILED"
    UPDATE_UNKNOWN = "UPDATE_UNKNOWN"


class FTWFieldDecision(str, Enum):
    WILL_UPDATE = "WILL_UPDATE"
    KEEP_CURRENT = "KEEP_CURRENT"
    NO_CHANGE = "NO_CHANGE"
    SKIP_EMPTY = "SKIP_EMPTY"
    CONFLICT = "CONFLICT"
    BLOCKED = "BLOCKED"


class FTWilliamsQueryState(str, Enum):
    NOT_QUERIED = "NOT_QUERIED"
    MATCHED = "MATCHED"
    FORM_5500_MISSING = "FORM_5500_MISSING"
    SCHEDULE_A_MISSING = "SCHEDULE_A_MISSING"
    PLAN_MATCH_REQUIRED = "PLAN_MATCH_REQUIRED"
    QUERY_FAILED = "QUERY_FAILED"


class FTWAutomationStatus(str, Enum):
    DISABLED = "DISABLED"
    PROCESSING = "PROCESSING"
    ACTION_NEEDED = "ACTION_NEEDED"
    BRING_FORWARD_REQUIRED = "BRING_FORWARD_REQUIRED"
    SAFE_TO_SEND = "SAFE_TO_SEND"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class FTWAutomationDecision(BaseModel):
    status: FTWAutomationStatus
    eligible: bool = False
    reasons: list[str] = Field(default_factory=list)
    next_action: str | None = None
    policy_version: str
    evaluated_at: datetime = Field(default_factory=datetime.utcnow)


class AutomationValidationRun(BaseModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    filing_ids: list[str]
    source_bindings: dict[str, str] = Field(default_factory=dict)
    targets: list[dict[str, str]] = Field(default_factory=list)
    state: Literal["PREPARING", "ACTIVE", "COMPLETE"] = "PREPARING"
    suppress_writes: bool = True
    created_by: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    rule_version: str = "schedule-a-global-automation-v2"
    results: dict[str, dict] = Field(default_factory=dict)


class AutomationValidationCreateRequest(BaseModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    filing_ids: list[str] = Field(min_length=1, max_length=2000)


class FTWLocalAgentDeviceStatus(str, Enum):
    CONNECTED = "CONNECTED"
    OFFLINE = "OFFLINE"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    REVOKED = "REVOKED"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    RESUMING = "RESUMING"
    WAITING = "WAITING"


class FTWLocalAgentJobStatus(str, Enum):
    QUEUED = "QUEUED"
    CLAIMED = "CLAIMED"
    SUBMITTED = "SUBMITTED"
    VERIFIED = "VERIFIED"
    ACTION_NEEDED = "ACTION_NEEDED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class FTWWorkspacePlanMappingStatus(str, Enum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    VERIFIED = "VERIFIED"
    DISABLED = "DISABLED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class FTWClientWorkspace(BaseModel):
    """A client security boundary for local FT Williams agents."""

    id: str | None = None
    name: str
    slug: str
    expected_account: str
    admin_subjects: list[str] = Field(default_factory=list)
    enabled: bool = True
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWClientWorkspaceCreateRequest(BaseModel):
    name: str
    slug: str
    expected_account: str
    admin_subjects: list[str] = Field(default_factory=list)


class FTWWorkspacePlanMapping(BaseModel):
    """A manually verified plan identity within one client workspace."""

    id: str | None = None
    workspace_id: str
    expected_account: str
    company_employer_id: str
    plan_number: str
    year: str
    plan_name: str
    ftw_customer_id: str
    ftw_plan_id: str
    ftw_browser_customer_id: str
    ftw_browser_plan_id: str
    verification_evidence: str
    status: FTWWorkspacePlanMappingStatus = FTWWorkspacePlanMappingStatus.VERIFIED
    verified_by: str
    verified_at: datetime = Field(default_factory=datetime.utcnow)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWWorkspacePlanMappingRequest(BaseModel):
    company_employer_id: str
    plan_number: str
    year: str
    plan_name: str
    ftw_customer_id: str
    ftw_plan_id: str
    ftw_browser_customer_id: str
    ftw_browser_plan_id: str
    verification_evidence: str


class FTWLocalAgentPairingCodeRequest(BaseModel):
    """Optional workspace binding for a one-time local-agent pairing code."""

    workspace_id: str | None = None


class FTWLocalAgentDevice(BaseModel):
    id: str | None = None
    name: str
    token_hash: str
    token_prefix: str
    expected_account: str
    workspace_id: str | None = None
    status: FTWLocalAgentDeviceStatus = FTWLocalAgentDeviceStatus.OFFLINE
    agent_version: str | None = None
    browser_ready: bool = False
    pause_requested: bool = False
    paused_at: datetime | None = None
    active_job_id: str | None = None
    active_claim_expires_at: datetime | None = None
    last_error: str | None = None
    last_seen_at: datetime | None = None
    paired_by: str | None = None
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWLocalAgentPairingCode(BaseModel):
    id: str | None = None
    code_hash: str
    code_prefix: str
    expected_account: str
    workspace_id: str | None = None
    created_by: str | None = None
    expires_at: datetime
    used_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class FTWLocalAgentJob(BaseModel):
    id: str | None = None
    filing_id: str
    run_id: str
    idempotency_key: str
    status: FTWLocalAgentJobStatus = FTWLocalAgentJobStatus.QUEUED
    target_url: str
    expected_account: str
    expected_plan_name: str
    expected_ein: str
    expected_plan_number: str
    expected_year: str
    workspace_id: str | None = None
    mapping_id: str | None = None
    assigned_device_id: str | None = None
    before_record_ids: list[str] = Field(default_factory=list)
    device_id: str | None = None
    claim_token_hash: str | None = None
    claim_expires_at: datetime | None = None
    claimed_at: datetime | None = None
    completed_at: datetime | None = None
    verification_started_at: datetime | None = None
    # Survives status/result resets. Cleared only for confirmed pre-click exits.
    operation_dispatched_at: datetime | None = None
    preflight_retry_at: datetime | None = None
    result_state: str | None = None
    result_message: str | None = None
    attempts: int = 0
    expires_at: datetime
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWLocalAgentPairingCodeResponse(BaseModel):
    pairing_code: str
    expires_at: datetime
    workspace_id: str | None = None


class FTWLocalAgentPairRequest(BaseModel):
    pairing_code: str
    device_name: str
    agent_version: str


class FTWLocalAgentPairResponse(BaseModel):
    device_id: str
    device_token: str
    expected_account: str
    workspace_id: str | None = None


class FTWLocalAgentHeartbeatRequest(BaseModel):
    agent_version: str
    browser_ready: bool
    login_required: bool = False
    last_error: str | None = None
    paused: bool = False
    waiting: bool = False


class FTWLocalAgentControlRequest(BaseModel):
    paused: bool


class FTWLocalAgentStatusResponse(BaseModel):
    enabled: bool
    connected: bool
    device_count: int = 0
    status: FTWLocalAgentDeviceStatus = FTWLocalAgentDeviceStatus.OFFLINE
    device_name: str | None = None
    agent_version: str | None = None
    last_seen_at: datetime | None = None
    last_error: str | None = None
    pause_requested: bool = False


class FTWLocalAgentJobPayload(BaseModel):
    id: str
    filing_id: str
    target_url: str
    expected_account: str
    expected_plan_name: str
    expected_ein: str
    expected_plan_number: str
    expected_year: str
    workspace_id: str | None = None
    mapping_id: str | None = None
    expires_at: datetime


class FTWLocalAgentClaimResponse(BaseModel):
    job: FTWLocalAgentJobPayload | None = None
    claim_token: str | None = None


class FTWLocalAgentCompleteRequest(BaseModel):
    claim_token: str
    state: Literal["SUBMITTED", "LOGIN_REQUIRED", "INVALID_TARGET", "PAGE_LAYOUT_CHANGED", "FAILED", "UNKNOWN_OUTCOME"]
    message: str


class FTWLocalAgentJobResultResponse(BaseModel):
    job_id: str
    status: FTWLocalAgentJobStatus
    result_state: str | None = None
    message: str | None = None


class FTWilliamsFailureType(str, Enum):
    NEEDS_RETRY = "NEEDS_RETRY"
    NEEDS_DATA_FIX = "NEEDS_DATA_FIX"
    NEEDS_PLAN_MATCH = "NEEDS_PLAN_MATCH"
    NEEDS_SERVICE_CHECK = "NEEDS_SERVICE_CHECK"


class ScheduleAContractType(str, Enum):
    UNKNOWN = "UNKNOWN"
    EXPERIENCE_RATED = "EXPERIENCE_RATED"
    NONEXPERIENCE_RATED = "NONEXPERIENCE_RATED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class FTWilliamsPlanYearResolution(str, Enum):
    USE_WORKSHEET = "USE_WORKSHEET"
    KEEP_FTW = "KEEP_FTW"


class FTWilliamsPlanLookupStatus(str, Enum):
    NOT_RUN = "NOT_RUN"
    MISSING_IDENTIFIERS = "MISSING_IDENTIFIERS"
    REQUEST_READY = "REQUEST_READY"
    MATCHED = "MATCHED"
    FOUND_NO_FTW_IDS = "FOUND_NO_FTW_IDS"
    MULTIPLE_MATCHES = "MULTIPLE_MATCHES"
    NOT_FOUND = "NOT_FOUND"
    FAILED = "FAILED"


class FieldRule(BaseModel):
    id: str | None = None
    key: str
    label: str
    ftw_field: str
    xml_tag: str | None = None
    mapping_mode: FieldRuleMappingMode = FieldRuleMappingMode.FTW_MAPPED
    priority: FieldPriority
    source: str
    form_section: str | None = None
    field_type: str
    existing_or_new: str = "BOTH"
    existing_behavior: str | None = None
    new_behavior: str | None = None
    notes: str | None = None
    client_notes: str | None = None
    aliases: list[str] = Field(default_factory=list)
    cardinality: FieldRuleCardinality = FieldRuleCardinality.SCALAR
    normalization_policy: str | None = None
    validators: list[str] = Field(default_factory=list)
    automatic_update_allowed: bool = True
    required: bool = False
    order: int = 0
    applicability: FieldRuleApplicability = FieldRuleApplicability.BOTH
    status: FieldRuleStatus = FieldRuleStatus.PUBLISHED
    version: int = 1
    updated_by: str | None = None
    change_reason: str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWFieldCatalogEntry(BaseModel):
    key: str
    label: str
    form_type: FormType
    form_section: str | None = None
    supported_years: list[str] = Field(default_factory=list)
    value_type: str
    format_hint: str
    current_tag: str | None = None
    update_tag: str | None = None
    update_supported: bool = False
    read_only_reason: str | None = None
    contract_version: str
    catalog_tier: str = "VERIFIED"


class FieldRuleDraftRequest(BaseModel):
    rule: FieldRule
    reason: str = ""


class FieldRuleActionRequest(BaseModel):
    reason: str
    version: int | None = None


class FieldRuleTestRequest(BaseModel):
    rule: FieldRule
    sample_field_name: str


class SourceEvidence(BaseModel):
    provider: str | None = None
    page: int | None = None
    source_text: str | None = None
    bounding_box: tuple[float, float, float, float] | None = None
    table_cell: tuple[int, int] | None = None


class ExtractionValidationResult(BaseModel):
    validator: str
    status: str
    reason: str = ""
    normalized_value: str | None = None


class NormalizedExtractionField(BaseModel):
    field_name: str
    value: str = ""
    candidate_values: list[str] = Field(default_factory=list)
    confidence: float = 0
    page: int | None = None
    source_text: str | None = None
    evidence: list[SourceEvidence] = Field(default_factory=list)
    validation_results: list[ExtractionValidationResult] = Field(default_factory=list)
    decision: str = "UNASSESSED"


class ScheduleABrokerMoneyRow(BaseModel):
    coverage: str | None = None
    amount: str = ""
    purpose: str | None = None


class ScheduleABrokerPaymentComponent(BaseModel):
    # Stable identity of the physical source cell, not an amount-based dedup key.
    component_id: str = Field(min_length=1)
    source_label: str
    amount: str
    source_page: int
    source_text: str


class ScheduleABrokerRow(BaseModel):
    name: str = ""
    address_line_1: str | None = None
    address_line_2: str | None = None
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    organization_code: str | None = None
    organization_code_defaulted: bool = False
    purpose: str | None = None
    commission_rows: list[ScheduleABrokerMoneyRow] = Field(default_factory=list)
    fee_rows: list[ScheduleABrokerMoneyRow] = Field(default_factory=list)
    commission_total: str | None = None
    fee_total: str | None = None
    printed_commission_total: str | None = None
    printed_fee_total: str | None = None
    payment_components: list[ScheduleABrokerPaymentComponent] = Field(default_factory=list)
    payment_rule_version: str | None = None
    commission_source_text: str | None = None
    fee_source_text: str | None = None
    source_page: int | None = None
    confidence: float = 0.9
    evidence: list[SourceEvidence] = Field(default_factory=list)
    validation_results: list[ExtractionValidationResult] = Field(default_factory=list)
    decision: str = "UNASSESSED"


class ScheduleABrokerMatch(BaseModel):
    extracted_index: int
    ftw_index: int | None = None
    status: str
    resolved: bool = False
    reason: str = ""
    candidate_ftw_indexes: list[int] = Field(default_factory=list)
    current_row: ScheduleABrokerRow | None = None
    reviewer_choice_status: str | None = None


class BrokerPaymentReconciliation(BaseModel):
    required: bool = False
    source: Literal['PRINTED_SOURCE', 'EXTRACTED_SOURCE', 'UNAVAILABLE', 'CONFLICTING_SOURCE'] = 'UNAVAILABLE'
    expected_commission: str | None = None
    expected_fees: str | None = None


class ScheduleABrokerRosterReview(BaseModel):
    state: Literal["VERIFIED", "VERIFIED_EMPTY", "NEEDS_REVIEW"] = "NEEDS_REVIEW"
    mode: Literal["REPLACE", "PRESERVE"] = "PRESERVE"
    write_strategy: Literal['MERGE'] | None = None
    acceptance_basis: Literal['EXTRACTION_POLICY', 'INDEPENDENT_VERIFICATION', 'REVIEWER_CONFIRMATION'] | None = None
    decision_policy_version: str | None = None
    merge_actions: list[dict] = Field(default_factory=list)
    source_sha256: str | None = None
    roster_sha256: str | None = None
    current_snapshot_sha256: str | None = None
    existing_count: int = 0
    replacement_count: int = 0
    reasons: list[str] = Field(default_factory=list)
    evidence: list[SourceEvidence] = Field(default_factory=list)
    other_disclosures: list[dict] = Field(default_factory=list)
    review_context_sha256: str | None = None
    reviewer_confirmation: dict | None = None
    destination_ready: bool | None = None
    destination_reason: str | None = None
    identity_reviews: list[dict] = Field(default_factory=list)
    identity_groups: list[dict] = Field(default_factory=list)
    verified_update: dict | None = None
    payment_reconciliation: BrokerPaymentReconciliation | None = None


class ScheduleAWorksheetValue(BaseModel):
    label: str
    value: str
    source: str | None = None
    coverage: str | None = None


class ScheduleABenefitBreakdownRow(BaseModel):
    benefit_type: str
    persons_covered: str | None = None
    premium: str | None = None
    source_page: int | None = None


class ScheduleAWorksheetSummary(BaseModel):
    source: str = ""
    carrier_name: str | None = None
    account_name: str | None = None
    account_number: str | None = None
    period_begin: str | None = None
    period_end: str | None = None
    ein: str | None = None
    naic_code: str | None = None
    coverage: str | None = None
    values: list[ScheduleAWorksheetValue] = Field(default_factory=list)
    benefit_rows: list[ScheduleABenefitBreakdownRow] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class NormalizedExtractionResult(BaseModel):
    provider: str
    fields: list[NormalizedExtractionField]
    raw: dict | list | str | None = None
    classification_signals: list[str] = Field(default_factory=list)
    schedule_a_broker_rows: list[ScheduleABrokerRow] = Field(default_factory=list)
    schedule_a_broker_roster: ScheduleABrokerRosterReview | None = None
    schedule_a_worksheet_summaries: list[ScheduleAWorksheetSummary] = Field(default_factory=list)


class ExtractedField(BaseModel):
    shared_decision_id: str | None = None
    shared_decision_version: str | None = None
    shared_year_resolution: str | None = None
    decision_revision: int = 0
    pending_decision_id: str | None = None
    applied_decision_id: str | None = None
    selected_source: str | None = None
    selected_source_field_id: str | None = None
    processing_warnings: list[str] = Field(default_factory=list)
    id: str | None = None
    filing_id: str
    source_field_name: str
    normalized_field_name: str
    mapped_rule_key: str | None = None
    mapped_label: str | None = None
    ftw_field: str | None = None
    xml_tag: str | None = None
    priority: FieldPriority = FieldPriority.LOW
    value: str = ""
    proposed_value: str = ""
    confidence: float = 0
    page: int | None = None
    source_text: str | None = None
    source_document_type: DocumentType | None = None
    form_type: FormType | None = None
    ftw_current_value: str | None = None
    ftw_resolved_tag: str | None = None
    keep_current_context: str | None = None
    status: ExtractedFieldStatus = ExtractedFieldStatus.MATCHED
    status_reason: str | None = None
    validation_results: list[ExtractionValidationResult] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ScheduleASourceGroupContext(BaseModel):
    group_key: str
    original_source_key: str
    original_source_sha256: str
    original_file_name: str
    pages: list[int]
    view_sha256: str
    parent_source_binding: str
    parent_field_binding: str
    benefit: str | None = None
    contract_number: str | None = None
    ready: bool = False


class ScheduleASourceGroupSummary(BaseModel):
    filing_id: str
    label: str
    pages: list[int]
    benefit: str | None = None
    contract_number: str | None = None
    ready: bool = False
    decision_required_count: int = 0
    automation_status: FTWAutomationStatus = FTWAutomationStatus.PROCESSING
    automation_reasons: list[str] = Field(default_factory=list)


class Filing(BaseModel):
    processing_summary: dict | None = None
    last_duplicate_detected_at: datetime | None = None
    last_duplicate_file_name: str | None = None
    last_retry_requested_at: datetime | None = None
    retry_job_id: str | None = None
    skipped_broker_count: int = 0
    import_identity_key: str | None = None
    import_reprocessing_job_id: str | None = None
    # Server-derived original-source binding; never an empty-roster replacement.
    schedule_a_zero_payment_source: dict | None = None
    schedule_a_parent_filing_id: str | None = None
    schedule_a_source_group: ScheduleASourceGroupContext | None = None
    schedule_a_group_ids: list[str] = Field(default_factory=list)
    schedule_a_grouping_state: Literal['PREPARING','READY'] | None = None
    qa_run_binding: dict | None = None
    automation_validation_run_id: str | None = None
    id: str | None = None
    file_name: str
    content_type: str
    file_size: int
    document_type: DocumentType = DocumentType.SCHEDULE_A
    package_document_count: int = 1
    status: FilingStatus = FilingStatus.UPLOADED
    s3_key: str
    s3_bucket: str | None = None
    storage_path: str | None = None
    package_documents: list[dict] = Field(default_factory=list)
    workspace_id: str | None = None
    dashboard_client_name: str | None = None
    dashboard_client_group_key: str | None = None
    dashboard_ein: str | None = None
    dashboard_plan_number: str | None = None
    dashboard_plan_name: str | None = None
    intake_source: str = "MANUAL"
    sharefile_item_id: str | None = None
    sharefile_parent_id: str | None = None
    sharefile_downloaded_at: datetime | None = None
    extraction_provider: str | None = None
    field_rule_set_version: str | None = None
    overall_confidence: float = 0
    missing_high_priority_count: int = 0
    missing_medium_priority_count: int = 0
    missing_low_priority_count: int = 0
    low_confidence_count: int = 0
    unmapped_count: int = 0
    review_field_count: int = 0
    found_field_count: int = 0
    excluded_field_count: int = 0
    decision_required_count: int = 0
    blocked_field_count: int = 0
    will_update_count: int = 0
    kept_current_count: int = 0
    skipped_empty_count: int = 0
    unchanged_count: int = 0
    schedule_a_contract_type: ScheduleAContractType = ScheduleAContractType.UNKNOWN
    schedule_a_contract_type_reason: str | None = None
    schedule_a_contract_type_confirmed: bool = False
    schedule_a_contract_type_confidence: float = 0
    schedule_a_contract_type_evidence: list[str] = Field(default_factory=list)
    schedule_a_classification_signals: list[str] = Field(default_factory=list)
    ftw_schedule_a_contract_type: ScheduleAContractType = ScheduleAContractType.UNKNOWN
    ftw_schedule_a_contract_type_reason: str | None = None
    schedule_a_broker_rows: list[ScheduleABrokerRow] = Field(default_factory=list)
    schedule_a_broker_roster: ScheduleABrokerRosterReview | None = None
    schedule_a_worksheet_summaries: list[ScheduleAWorksheetSummary] = Field(default_factory=list)
    proposed_xml: str | None = None
    automation_status: FTWAutomationStatus = FTWAutomationStatus.DISABLED
    automation_reasons: list[str] = Field(default_factory=list)
    automation_next_action: str | None = None
    automation_policy_version: str | None = None
    automation_last_evaluated_at: datetime | None = None
    automation_completed_at: datetime | None = None
    ftw_send_operation_id: str | None = None
    ftw_send_operation_state: str | None = None
    verified_update_count: int | None = None
    verified_update_at: datetime | None = None
    verified_update_action: str | None = None
    verified_receipt_id: str | None = None
    automation_run_id: str | None = None
    automation_bring_forward_approved_target_key: str | None = None
    automation_bring_forward_approved_at: datetime | None = None
    automation_bring_forward_target_key: str | None = None
    automation_bring_forward_submitted_at: datetime | None = None
    automation_bring_forward_verified_at: datetime | None = None
    automation_bring_forward_before_record_ids: list[str] = Field(default_factory=list)
    automation_bring_forward_new_record_ids: list[str] = Field(default_factory=list)
    automation_lease_id: str | None = None
    automation_lease_expires_at: datetime | None = None
    error_message: str | None = None
    rejection_reason: str | None = None
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("proposed_xml")
    @classmethod
    def redact_legacy_proposed_xml(cls, value: str | None) -> str | None:
        return replace_ftw_xml_key(value) if value else value


class FilingDetail(Filing):
    schedule_a_groups: list[ScheduleASourceGroupSummary] = Field(default_factory=list)
    fields: list[ExtractedField] = Field(default_factory=list)
    events: list["ReviewEvent"] = Field(default_factory=list)
    jobs: list["ExtractionJob"] = Field(default_factory=list)
    audit_logs: list["AuditLog"] = Field(default_factory=list)
    ftw_review: "FTWilliamsReview | None" = None


class ExtractionJob(BaseModel):
    id: str | None = None
    filing_id: str
    status: ExtractionJobStatus = ExtractionJobStatus.QUEUED
    provider: str = "GroundX"
    attempts: int = 0
    max_attempts: int = 3
    last_error: str | None = None
    next_retry_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class RawExtraction(BaseModel):
    id: str | None = None
    filing_id: str
    job_id: str | None = None
    provider: str
    raw: dict | list | str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ReviewEvent(BaseModel):
    id: str | None = None
    filing_id: str
    type: str
    field_id: str | None = None
    before: str | None = None
    after: str | None = None
    reason: str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class AuditLog(BaseModel):
    id: str | None = None
    filing_id: str | None = None
    event: str
    message: str
    details: dict | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class FieldEditRequest(BaseModel):
    proposed_value: str
    mark_missing: bool = False
    decision: Literal["SET_VALUE", "KEEP_CURRENT"] = "SET_VALUE"
    request_id: str | None = Field(default=None,min_length=8,max_length=100)
    expected_revision: int | None = Field(default=None,ge=0)


class RejectRequest(BaseModel):
    reason: str = ""


class ApproveRequest(BaseModel):
    reason: str = ""
    send_to_ftw: bool = False
    refresh_current_before_update: bool = True
    run_edit_checks: bool = False
    override_blockers: bool = False


class ShareFileStatus(BaseModel):
    configured: bool
    message: str
    subdomain: str | None = None
    intake_folder_id: str | None = None
    configured_folder_ids: list[str] = Field(default_factory=list)
    discover_shared_folders: bool = False
    shared_root_folder_id: str | None = None
    scan_scope: str | None = None
    connected: bool = False


class ShareFileOAuthToken(BaseModel):
    id: str | None = None
    provider: str = "sharefile"
    subdomain: str
    apicp: str = "sf-api.com"
    appcp: str = "sharefile.com"
    token_type: str = "Bearer"
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWilliamsQueryRequest(BaseModel):
    operation: str
    customer_id: str | None = None
    plan_id: str | None = None
    year: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    year_end: str | None = None
    ftw_seq_no: str | None = None
    company_employer_id: str | None = None
    plan_number: str | None = None
    company_name: str | None = None
    company_state: str | None = None
    send: bool = False


class FTWilliamsStatusItem(BaseModel):
    type: str | None = None
    error_code: str | None = None
    error_desc: str | None = None
    customer_id: str | None = None
    plan_id: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    ftw_seq_no: str | None = None
    plan_name: str | None = None
    plan_year: str | None = None
    status_success: str | None = None
    successful_fields: list[str] = Field(default_factory=list)
    query_results: dict[str, str] = Field(default_factory=dict)
    query_subparts: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    query_result_record_count: int = Field(default=1, ge=1)


class FTWilliamsQueryResponse(BaseModel):
    operation: str
    configured: bool
    sent: bool
    request_xml: str
    http_status: int | None = None
    success: bool = False
    statuses: list[FTWilliamsStatusItem] = Field(default_factory=list)
    raw_response: str | None = None
    error: str | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    elapsed_ms: int | None = None


class FTWilliamsSchemaField(BaseModel):
    var: str
    prompt_text: str | None = None
    required: bool = False
    field_type: str | None = None
    expected_format: str | None = None
    max_length: int | None = None
    allowed_values: list[str] = Field(default_factory=list)
    section: str | None = None
    default_value: str | None = None


class FTWilliamsSchemaSnapshot(BaseModel):
    cache_key: str
    checklist: str
    plan_type: str
    checklist_version: str
    status: str = "FRESH"
    source: str = "FTW_DOC_SCHEMA"
    fields: list[FTWilliamsSchemaField] = Field(default_factory=list)
    fetched_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at: datetime
    last_error: str | None = None


class FTWilliamsSchemaValidationIssue(BaseModel):
    tag: str
    value: str = ""
    reason: str
    expected_format: str | None = None
    correction: str | None = None


class FTWilliamsSchemaValidationResult(BaseModel):
    valid: bool = True
    mode: str = "OBSERVE"
    schema_source: str
    schema_version: str | None = None
    issues: list[FTWilliamsSchemaValidationIssue] = Field(default_factory=list)
    validated_at: datetime = Field(default_factory=datetime.utcnow)


class FTWilliamsOperationDiagnostic(BaseModel):
    operation: str
    sent: bool = False
    http_status: int | None = None
    outcome_code: str
    response_received: bool = False
    response_content_type: str | None = None
    response_content_length: str | None = None
    request_id: str | None = None
    elapsed_ms: int | None = None
    error_code: str | None = None
    error_description: str | None = None
    response_excerpt: str | None = None


class FTWilliamsEditCheckIssue(BaseModel):
    code: str
    message: str
    status_type: str | None = None
    form_type: str = "FTW"
    schedule_seq_no: str | None = None
    schedule_desc: str | None = None
    field_line: str | None = None
    field_label: str | None = None
    current_value: str | None = None
    correction: str | None = None


class FTWilliamsHistoryItem(BaseModel):
    id: str | None = None
    filing_id: str
    filing_name: str
    filing_status: FilingStatus | None = None
    action: str
    action_label: str
    status: str
    message: str
    company_employer_id: str | None = None
    plan_number: str | None = None
    plan_name: str | None = None
    sponsor_name: str | None = None
    customer_id: str | None = None
    plan_id: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    year: str | None = None
    updated_field_count: int | None = None
    error_message: str | None = None
    created_at: datetime


class FTWilliamsHistoryResponse(BaseModel):
    range: str
    days: int
    items: list[FTWilliamsHistoryItem] = Field(default_factory=list)


class FTWilliamsFailureIssueGroup(BaseModel):
    label: str
    count: int = 1


class FTWilliamsFailureQueueSummary(BaseModel):
    filing_id: str
    filing_name: str
    filing_status: FilingStatus
    review_status: FTWilliamsReviewStatus
    failure_type: FTWilliamsFailureType
    short_reason: str
    next_action: str | None = None
    plan_name: str | None = None
    sponsor_name: str | None = None
    company_employer_id: str | None = None
    plan_number: str | None = None
    customer_id: str | None = None
    plan_id: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    year: str | None = None
    attempted_field_count: int = 0
    issue_count: int = 1
    issue_groups: list[FTWilliamsFailureIssueGroup] = Field(default_factory=list)
    failed_at: datetime
    last_action_label: str = "Update failed"
    error_code: str | None = None
    can_dismiss: bool = True


class FTWilliamsFailureQueueItem(FTWilliamsFailureQueueSummary):
    failure_reason: str
    technical_details: str | None = None
    operation_diagnostics: list[FTWilliamsOperationDiagnostic] = Field(default_factory=list)
    edit_check_issues: list[FTWilliamsEditCheckIssue] = Field(default_factory=list)


class FTWilliamsFailureCounts(BaseModel):
    active: int = 0
    needs_retry: int = 0
    needs_data_fix: int = 0
    needs_plan_match: int = 0
    needs_service_check: int = 0


class FTWilliamsFailureQueueResponse(BaseModel):
    total: int
    page: int = 1
    page_size: int = 10
    total_pages: int = 1
    counts: FTWilliamsFailureCounts = Field(default_factory=FTWilliamsFailureCounts)
    items: list[FTWilliamsFailureQueueSummary] = Field(default_factory=list)


class FTWilliamsFailureNotificationResponse(BaseModel):
    total: int
    counts: FTWilliamsFailureCounts = Field(default_factory=FTWilliamsFailureCounts)
    items: list[FTWilliamsFailureQueueSummary] = Field(default_factory=list)


class FTWilliamsComparisonField(BaseModel):
    shared_decision_id: str | None = None
    shared_decision_version: str | None = None
    decision_policy_version: str | None = None
    field_owner: Literal['ORDINARY', 'BROKERS'] = 'ORDINARY'
    blocking_category: Literal['CONFLICT', 'TECHNICAL'] | None = None
    selected_source: str | None = None
    field_id: str | None = None
    rule_key: str | None = None
    label: str
    form_type: FormType | None = None
    source_document_type: DocumentType | None = None
    ftw_tag: str | None = None
    current_value: str = ""
    extracted_value: str = ""
    proposed_value: str = ""
    # Display-only value. A pending source review still prevents transmission.
    staged_value: str | None = None
    confidence: float = 0
    priority: FieldPriority = FieldPriority.LOW
    extraction_status: ExtractedFieldStatus = ExtractedFieldStatus.MATCHED
    changed: bool = False
    update_included: bool = False
    update_exclusion_reason: str | None = None
    validation_status: str = "VALID"
    validation_message: str | None = None
    validation_expected_format: str | None = None
    validation_normalized_value: str | None = None
    validation_blocking: bool = False
    # Optional for backward compatibility with reviews persisted before the
    # explicit decision engine was introduced; the UI retains its legacy
    # grouping fallback until the next review refresh computes a decision.
    decision: FTWFieldDecision | None = None
    decision_reason: str | None = None
    processing_warnings: list[str] = Field(default_factory=list)


class ClientRejectedField(BaseModel):
    tag: str
    label: str | None = None
    value: str | None = None
    reason: str | None = None
    suggested_value: str | None = None
    form_type: FormType | None = None
    field_id: str | None = None


class FTWilliamsPlanLookup(BaseModel):
    status: FTWilliamsPlanLookupStatus = FTWilliamsPlanLookupStatus.NOT_RUN
    company_employer_id: str | None = None
    plan_number: str | None = None
    year: str | None = None
    plan_name: str | None = None
    sponsor_name: str | None = None
    company_state: str | None = None
    company_name_candidates: list[str] = Field(default_factory=list)
    request_xml: str | None = None
    response_xml: str | None = None
    error_message: str | None = None
    matches: list[dict] = Field(default_factory=list)
    matched_identity: dict | None = None
    ftw_browser_customer_id: str | None = None
    ftw_browser_plan_id: str | None = None
    browser_mapping_confirmed: bool = False


class ClientFacingError(BaseModel):
    title: str
    message: str
    reason: str | None = None
    next_action: str | None = None
    severity: str = "error"
    source: str = "System"
    code: str | None = None
    technical_details: str | None = None
    rejected_fields: list[ClientRejectedField] = Field(default_factory=list)


class FTWilliamsUpdateReceipt(BaseModel):
    receipt_id: str
    action: Literal[
        "FORM_5500_UPDATED",
        "SCHEDULE_A_UPDATED",
        "SCHEDULE_A_CREATED",
        "FORM_5500_AND_SCHEDULE_A_UPDATED",
        "FORM_5500_UPDATED_AND_SCHEDULE_A_CREATED",
    ]
    verified_at: datetime
    year: str | None = None
    ftw_seq_no: str | None = None
    schedule_desc: str | None = None
    carrier_name: str | None = None
    carrier_ein: str | None = None
    contract_number: str | None = None
    plan_name: str | None = None
    plan_number: str | None = None
    ftw_plan_url: str | None = None


class FTWAttachmentCountStatus(BaseModel):
    state: Literal['NOT_CHECKED', 'PENDING', 'VERIFIED', 'UNAVAILABLE'] = 'NOT_CHECKED'
    current_count: str | None = None
    expected_count: int | None = None
    reason: str | None = None
    attempted: bool = False
    verified_at: datetime | None = None
    inventory_sha256: str | None = None


class FTWilliamsReview(BaseModel):
    schedule_a_attachment_count: FTWAttachmentCountStatus | None = None
    decision_policy_version: str | None = None
    update_progress: Literal['PENDING', 'PARTIAL', 'COMPLETE'] = 'PENDING'
    source_context_sha256: str | None = None
    id: str | None = None
    filing_id: str
    status: FTWilliamsReviewStatus = FTWilliamsReviewStatus.PREVIEW_READY
    configured: bool = False
    current_query_sent: bool = False
    current_query_success: bool = False
    current_query_complete: bool | None = None
    query_state: FTWilliamsQueryState = FTWilliamsQueryState.NOT_QUERIED
    current_year_exists: bool = False
    bring_forward_required: bool = False
    ftw_editable: bool | None = None
    ftw_locked_status: str | None = None
    ftw_signed_status: str | None = None
    ftw_filing_status: str | None = None
    ftw_plan_url: str | None = None
    comparison_year: str | None = None
    comparison_year_source: str | None = None
    plan_year_conflict: dict | None = None
    plan_year_resolution: FTWilliamsPlanYearResolution | None = None
    plan_year_resolution_begin: str | None = None
    plan_year_resolution_end: str | None = None
    schedule_a_match: dict | None = None
    schedule_a_candidates: list[dict] = Field(default_factory=list)
    schedule_a_records: list[dict] = Field(default_factory=list)
    schedule_a_broker_rows: list[ScheduleABrokerRow] = Field(default_factory=list)
    schedule_a_broker_roster: ScheduleABrokerRosterReview | None = None
    schedule_a_broker_matches: list[ScheduleABrokerMatch] = Field(default_factory=list)
    schedule_a_broker_match_complete: bool = True
    broker_updates_pending: bool = False
    skipped_broker_count: int = 0
    broker_update_verified: bool = False
    decision_required_count: int = 0
    blocked_field_count: int = 0
    will_update_count: int = 0
    kept_current_count: int = 0
    skipped_empty_count: int = 0
    unchanged_count: int = 0
    schedule_a_worksheet_summaries: list[ScheduleAWorksheetSummary] = Field(default_factory=list)
    schedule_a_contract_type: ScheduleAContractType = ScheduleAContractType.UNKNOWN
    schedule_a_contract_type_reason: str | None = None
    schedule_a_contract_type_confirmed: bool = False
    schedule_a_contract_type_confidence: float = 0
    schedule_a_contract_type_evidence: list[str] = Field(default_factory=list)
    ftw_schedule_a_contract_type: ScheduleAContractType = ScheduleAContractType.UNKNOWN
    ftw_schedule_a_contract_type_reason: str | None = None
    schedule_a_contract_type_mismatch: bool = False
    customer_id: str | None = None
    plan_id: str | None = None
    year: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    ftw_browser_customer_id: str | None = None
    ftw_browser_plan_id: str | None = None
    browser_mapping_confirmed: bool = False
    ftw_seq_no: str | None = None
    plan_lookup: FTWilliamsPlanLookup | None = None
    query_request_xml: str | None = None
    query_response_xml: str | None = None
    form_5500_current_values: dict[str, str] = Field(default_factory=dict)
    schedule_a_current_values: dict[str, str] = Field(default_factory=dict)
    update_xml_5500: str | None = None
    update_xml_schedule_a: str | None = None
    update_response_xml: str | None = None
    update_verification_attempted: bool = False
    update_verification_success: bool | None = None
    update_verification_mismatches: list[dict] = Field(default_factory=list)
    update_verification_request_xml: str | None = None
    update_verification_response_xml: str | None = None
    update_readback_observations: list[dict] = Field(default_factory=list)
    schedule_a_restore_attempted: bool = False
    schedule_a_restore_success: bool | None = None
    schedule_a_restore_response_xml: str | None = None
    schedule_a_restore_verification_request_xml: str | None = None
    schedule_a_restore_verification_response_xml: str | None = None
    schedule_a_restore_verification_mismatches: list[dict] = Field(default_factory=list)
    update_attempted_count: int = 0
    update_confirmed_count: int = 0
    update_remaining_count: int = 0
    update_results: list[dict] = Field(default_factory=list)
    update_receipt: FTWilliamsUpdateReceipt | None = None
    update_retry_count: int = 0
    update_diagnostics: list[FTWilliamsOperationDiagnostic] = Field(default_factory=list)
    schema_validation_results: list[FTWilliamsSchemaValidationResult] = Field(default_factory=list)
    schema_validation_blocked: bool = False
    query_access_verified: bool = False
    update_access_status: str = "NOT_ATTEMPTED"
    edit_check_baseline_request_xml: str | None = None
    edit_check_baseline_response_xml: str | None = None
    edit_check_baseline_success: bool | None = None
    edit_check_baseline_issues: list[FTWilliamsEditCheckIssue] = Field(default_factory=list)
    edit_check_request_xml: str | None = None
    edit_check_response_xml: str | None = None
    edit_check_final_success: bool | None = None
    edit_check_final_issues: list[FTWilliamsEditCheckIssue] = Field(default_factory=list)
    edit_check_validation_status: str = "NOT_RUN"
    edit_check_new_issues: list[FTWilliamsEditCheckIssue] = Field(default_factory=list)
    edit_check_resolved_issues: list[FTWilliamsEditCheckIssue] = Field(default_factory=list)
    audit_pdf_status: str = "NOT_REQUESTED"
    audit_pdf_key: str | None = None
    audit_pdf_bucket: str | None = None
    audit_pdf_local_path: str | None = None
    audit_pdf_sha256: str | None = None
    audit_pdf_created_at: datetime | None = None
    audit_pdf_error: str | None = None
    error_message: str | None = None
    client_error: ClientFacingError | None = None
    active_failure: bool = False
    active_failure_reason: str | None = None
    active_failure_client_error: ClientFacingError | None = None
    active_failure_type: FTWilliamsFailureType | None = None
    active_failure_issue_count: int | None = None
    active_failure_issue_groups: list[FTWilliamsFailureIssueGroup] = Field(default_factory=list)
    active_failure_at: datetime | None = None
    failure_dismissed_at: datetime | None = None
    failure_dismissed_reason: str | None = None
    fields: list[FTWilliamsComparisonField] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("client_error", "active_failure_client_error", mode="before")
    @classmethod
    def normalize_legacy_empty_client_error(cls, value):
        # Older reviews may contain an empty embedded document. Treat it as
        # "no friendly error" so those records remain readable in the queue.
        return None if value == {} else value

    @field_serializer("update_xml_5500", "update_xml_schedule_a")
    def redact_update_preview_key(self, value: str | None) -> str | None:
        return replace_ftw_xml_key(value) if value else value


class FTWilliamsPrepareReviewRequest(BaseModel):
    send_queries: bool = False


class FTWilliamsManualMatchRequest(BaseModel):
    customer_id: str | None = None
    plan_id: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    ftw_browser_customer_id: str | None = None
    ftw_browser_plan_id: str | None = None
    ftw_plan_url: str | None = None
    year: str | None = None


class FTWilliamsScheduleAMatchRequest(BaseModel):
    ftw_seq_no: str | None = None
    carrier: str | None = None
    carrier_ein: str | None = None
    contract: str | None = None
    create_new: bool = False
    confirm_new_target: bool = False
    schedule_desc: str | None = None


class FTWilliamsBrokerMatchDecision(BaseModel):
    extracted_index: int
    ftw_index: int | None = None
    create_new: bool = False


class FTWilliamsBrokerMatchesRequest(BaseModel):
    decisions: list[FTWilliamsBrokerMatchDecision] = Field(default_factory=list)


class BrokerDisclosureDecision(BaseModel):
    disclosure_id: str
    treatment: Literal["INCLUDED", "SUPPORTING_ONLY", "UNRESOLVED"]


class BrokerRosterReviewRequest(BaseModel):
    expected_context: str
    source_verified: bool = False
    accept_partial_addresses: bool = False
    complete_list_confirmed: bool = False
    reason: str = Field(default="", max_length=2000)
    empty_list_evidence: str = Field(default="", max_length=2000)
    disclosure_decisions: list[BrokerDisclosureDecision] = Field(default_factory=list)
    row_sources: list[str] = Field(default_factory=list)
    excluded_source_indexes: list[int] = Field(default_factory=list)


class BrokerIdentityReviewRequest(BaseModel):
    expected_context: str
    group_id: str
    choice: Literal["SAME", "SEPARATE"]
    address_source_index: int | None = None
    verified: bool = False
    reason: str = Field(default="", max_length=2000)


class FTWilliamsScheduleABrokerRowsRequest(BaseModel):
    rows: list[ScheduleABrokerRow] = Field(default_factory=list)
    edited_index: int | None = None
    action: Literal["edited", "excluded", "reviewed", "identity_reviewed"] = "edited"
    review: BrokerRosterReviewRequest | None = None
    identity_review: BrokerIdentityReviewRequest | None = None


class FTWilliamsScheduleAContractTypeRequest(BaseModel):
    contract_type: ScheduleAContractType
    reason: str | None = None


class FTWilliamsPlanYearResolutionRequest(BaseModel):
    resolution: FTWilliamsPlanYearResolution


class FTWilliamsSendUpdateRequest(BaseModel):
    request_id: str | None = Field(default=None, min_length=8, max_length=100)
    reason: str = ""
    refresh_current_before_update: bool = True
    run_edit_checks: bool = False
    selected_field_ids: list[str] | None = None
    include_broker_updates: bool = False


class FTWilliamsDismissFailureRequest(BaseModel):
    reason: str = "Dismissed by operator"


class FTWilliamsBringForwardReconcileRequest(BaseModel):
    """Explicit operator decision for a stale/uncertain Bring Forward attempt."""

    resolution: Literal["VERIFY_CURRENT", "RESET_FAILED"]
    reason: str = ""


class FTWilliamsPlanMapping(BaseModel):
    id: str | None = None
    company_employer_id: str
    plan_number: str
    year: str | None = None
    plan_name: str | None = None
    plan_name_key: str | None = None
    sponsor_name: str | None = None
    customer_id: str | None = None
    plan_id: str | None = None
    ftw_customer_id: str | None = None
    ftw_plan_id: str | None = None
    ftw_browser_customer_id: str | None = None
    ftw_browser_plan_id: str | None = None
    browser_mapping_confirmed: bool = False
    browser_mapping_confirmed_at: datetime | None = None
    source: str = "MANUAL"
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
