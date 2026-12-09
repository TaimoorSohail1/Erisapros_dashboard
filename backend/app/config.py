from functools import lru_cache
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_environment: str = "development"
    mongodb_uri: str | None = None

    auth_enabled: bool = False
    cognito_region: str | None = None
    cognito_user_pool_id: str | None = None
    cognito_app_client_id: str | None = None
    field_rules_admin_emails: str = "support@highlandtech.ai"

    @property
    def field_rules_admin_email_set(self) -> set[str]:
        return {item.strip().lower() for item in self.field_rules_admin_emails.split(",") if item.strip()}

    aws_region: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    s3_bucket_name: str | None = None

    eyelevel_api_key: str | None = None
    eyelevel_extract_url: str | None = None

    groundx_api_key: str | None = None
    groundx_bucket_id: int | None = None
    groundx_api_base_url: str = "https://api.groundx.ai/api/v1"
    groundx_poll_seconds: float = 3
    groundx_max_wait_seconds: int = 90
    # Allow the complete Schedule A operation to finish its bounded ingestion,
    # structured-output, and X-Ray checks. This is intentionally longer than
    # one ingestion polling window so completed jobs do not fall back locally
    # while their extraction artifact is still becoming available.
    groundx_operation_timeout_seconds: float = 240
    groundx_xray_fetch_attempts: int = 3
    # Read workflow JSON when the assigned GroundX bucket supports it. Missing
    # extract artifacts safely fall back to X-Ray/local extraction.
    groundx_structured_extract_enabled: bool = True
    # Browser requests pass through CloudFront, whose origin response timeout is
    # 60 seconds. GroundX commonly needs 35-45 seconds to ingest a PDF before
    # its structured/X-Ray artifacts are available, so leave it almost the full
    # origin window while retaining a small response/serialization margin.
    field_rule_qa_timeout_seconds: float = 55
    allow_pdf_text_fallback: bool = False
    low_confidence_threshold: float = 0.8
    # The canonical Schedule A validator first runs in shadow mode so its
    # decisions can be compared with production without changing proposals.
    schedule_a_canonical_validation_enabled: bool = False
    schedule_a_canonical_validation_shadow_enabled: bool = True
    # Operator-controlled, source-hash-bound client approvals. This does not
    # enable or otherwise alter FTWilliam automation/update controls.
    schedule_a_clarifications_path: str | None = None

    sharefile_subdomain: str | None = "erisapros"
    sharefile_client_id: str | None = None
    sharefile_client_secret: str | None = None
    sharefile_redirect_url: str | None = None
    sharefile_webhook_url: str | None = None
    sharefile_webhook_token: str | None = None
    sharefile_intake_folder_id: str | None = None
    sharefile_intake_folder_path: str | None = None
    sharefile_discover_shared_folders: bool = False
    sharefile_shared_root_folder_id: str | None = None
    sharefile_poll_enabled: bool = True
    # Maintenance pauses admission only; accepted extraction/decision jobs drain.
    sharefile_intake_paused: bool = False
    # Enable after existing content identities have been reconciled/backfilled.
    sharefile_content_dedup_enabled: bool = False
    sharefile_poll_interval_seconds: int = 1800
    sharefile_webhook_auto_register_enabled: bool = False
    sharefile_webhook_discovery_interval_seconds: int = 3600
    # Frequent polls run a quick top-level scan that only looks for folders
    # that appeared since the last sweep; the exhaustive deep sweep runs at
    # most this often. See ShareFileService.sync_changes.
    sharefile_deep_scan_interval_hours: int = 12
    # How many folder levels below a client the quick scan always lists
    # (minimum 1, so every client's own subfolders are always seen). Below
    # that it follows the filing structure only (5500 Filing > year folder >
    # Schedule A's). Raising this notices unusually named folders sooner at
    # a steep cost in listing calls per poll.
    sharefile_quick_scan_depth: int = 1
    # Production sends all ShareFile scans, webhooks, and extraction work to
    # a dedicated ECS worker through SQS. The API never executes that work.
    sharefile_work_queue_url: str | None = None
    # Surface any Schedule A upload that has not reached Review/Ready/Failed
    # within this window. The scheduled poll remains the recovery backstop.
    sharefile_upload_finality_timeout_seconds: int = 1800

    ftwlink_key_id: str | None = None
    ftwlink_endpoint_url: str | None = None
    ftwlink_sandbox_customer_id: str | None = None
    ftwlink_sandbox_plan_id: str | None = None
    ftwlink_sandbox_year: str | None = None
    ftwlink_sandbox_ftw_customer_id: str | None = None
    ftwlink_sandbox_ftw_plan_id: str | None = None
    ftwlink_sandbox_year_end: str | None = None
    # Schedule A writes are replace-style at the vendor. Keep this capability
    # independently switchable so production can fail closed if FT returns an
    # ambiguous response or demonstrates destructive behavior.
    ftwlink_schedule_a_updates_enabled: bool = False
    # Emergency rollback switch for FT Williams' replace-style Schedule A API.
    # Normal operation preserves every current sibling record and changes only
    # the explicitly selected Schedule A, so multi-record plans stay enabled.
    ftwlink_schedule_a_single_record_only: bool = False
    # Live checklist schemas are cached for one day. DOL Schedule A writes use
    # the separately published, versioned DOL contract until FT exposes an
    # equivalent live schema endpoint for DOL forms.
    ftw_schema_cache_ttl_seconds: int = 86400
    ftw_schema_validation_enabled: bool = True
    # Release schema enforcement in observation mode first. Invalid values are
    # always recorded; this flag decides whether a send is blocked.
    ftw_schema_enforcement_enabled: bool = False
    ftw_auto_edit_checks_enabled: bool = False
    ftw_pdf_audit_enabled: bool = False
    # Straight-through FT Williams processing is released behind independent
    # controls. All three default off so the established reviewer workflow is
    # unchanged until a test-plan allowlist is configured explicitly.
    ftw_automation_enabled: bool = False
    # Plan-level count maintenance; enabled only after vendor write/read-back proof.
    ftw_attachment_count_sync_enabled: bool = False
    field_decision_async_enabled: bool = True
    ftw_automation_bring_forward_enabled: bool = False
    # Demo-only convenience switch. Exact account, plan, EIN, plan number,
    # year, browser mapping, and allowlist checks still run before a job is
    # queued. Keep disabled everywhere except an isolated test workspace.
    ftw_automation_auto_bring_forward_enabled: bool = False
    ftw_automation_auto_send_enabled: bool = False
    ftw_automation_confidence_threshold: float = 0.95
    ftw_automation_policy_version: str = "2026-09-12-v4"
    ftw_automation_allowed_targets_json: str = "[]"
    # QA-only folder IDs are retained after run closure as deny-by-default
    # tombstones. Ordinary filings never load the private registry.
    ftw_qa_guard_folder_ids_json: str = "[]"
    ftw_qa_registry_s3_key: str | None = None
    ftw_automation_lease_seconds: int = 600
    # Optional client-local Bring Forward agent. Disabled by default so the
    # established cloud/manual workflow is unchanged until device QA passes.
    ftw_local_agent_enabled: bool = False
    # Keep the legacy demo canary unchanged until its mappings are migrated.
    ftw_local_agent_workspace_routing_enabled: bool = False
    ftw_local_agent_expected_account: str = "HighlandTech"
    ftw_local_agent_pairing_ttl_seconds: int = 600
    ftw_local_agent_heartbeat_ttl_seconds: int = 90
    ftw_local_agent_job_ttl_seconds: int = 900
    ftw_local_agent_claim_ttl_seconds: int = 180
    # Browser credentials are never stored in application configuration. A
    # designated operator signs into the FT Williams demo account once and saves a
    # Playwright storage-state file outside source control.
    ftw_browser_storage_state_path: str | None = None
    ftw_browser_storage_state_json: str | None = None
    ftw_browser_headless: bool = True
    ftw_browser_timeout_seconds: int = 45
    ftw_browser_audit_directory: str = "outputs/ftw-automation"
    # FT Williams Schedule A slots are independent. Query a small batch in
    # parallel to reduce latency without flooding the upstream service.
    ftw_slot_query_concurrency: int = 5
    # PlanIDs_Batch can contain thousands of plans. Only probe a ranked,
    # metadata-relevant subset; otherwise require an explicit manual match.
    ftw_plan_lookup_probe_limit: int = 10
    # Current-data snapshots are identical for every filing that belongs to
    # the same FT Williams plan and year.
    ftw_snapshot_ttl_seconds: int = 300
    # Keep extraction bounded so bulk ShareFile uploads remain responsive.
    filing_extraction_concurrency: int = 4
    ftw_plan_page_url_template: str = (
        "https://ftwilliam.com/cgi-bin/index.cgi?"
        "#go=iframe&page=/cgi-bin/PlanDoc2.cgi&PerformDoc5500=1&"
        "plan={ftw_browser_customer_id},{ftw_browser_plan_id}&Year={year}"
    )

    @property
    def is_production(self) -> bool:
        return self.app_environment.strip().lower() == "production"

    def validate_runtime(self) -> None:
        if not self.is_production:
            return

        missing = []
        if not self.mongodb_uri:
            missing.append("MONGODB_URI")
        elif (urlsplit(self.mongodb_uri).hostname or "").lower() in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise RuntimeError(
                "Production requires a remote MongoDB connection; localhost is not persistent or reachable from ECS."
            )
        if not self.aws_region:
            missing.append("AWS_REGION")
        if not self.s3_bucket_name:
            missing.append("S3_BUCKET_NAME")
        if not self.auth_enabled:
            missing.append("AUTH_ENABLED=true")
        if not self.cognito_region:
            missing.append("COGNITO_REGION")
        if not self.cognito_user_pool_id:
            missing.append("COGNITO_USER_POOL_ID")
        if not self.cognito_app_client_id:
            missing.append("COGNITO_APP_CLIENT_ID")
        if not self.sharefile_webhook_token:
            missing.append("SHAREFILE_WEBHOOK_TOKEN")
        if not self.sharefile_work_queue_url:
            missing.append("SHAREFILE_WORK_QUEUE_URL")
        if missing:
            raise RuntimeError(
                "Production configuration is incomplete. Missing: " + ", ".join(missing)
            )

    model_config = SettingsConfigDict(
        env_file=(".env.local", "../.env.local", "backend/.env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
