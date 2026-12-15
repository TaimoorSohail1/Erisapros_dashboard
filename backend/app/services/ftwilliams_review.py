from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import re
import time
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

from app.config import get_settings
from app.services.automatic_update_policy import POLICY_VERSION, COUPLED_YEAR_KEYS, field_owner, apply_schedule_a_source_priority, unresolved_ordinary_fields, schedule_prerequisites
from app.services.schedule_a_customer_rules import (
    DEFAULT_CODE_REASON,
    default_blank_organization_codes,
    default_blank_broker_values,
    has_broker_recipient_name,
    normalize_broker_payment_purposes,
)
from app.services.schedule_a_broker_validation import SOURCE_REVIEW_VALIDATORS
from app.services.schedule_a_broker_roster import broker_roster_is_complete, broker_row_has_payment, bind_roster_review, source_roster_review
from app.services.schedule_a_broker_matching import BROKER_IDENTITY_ATTRIBUTES, broker_identity_review_key, broker_identity_is_confirmed
from app.models import (
    AuditLog,
    ClientFacingError,
    DocumentType,
    ExtractionValidationResult,
    ExtractedField,
    ExtractedFieldStatus,
    FieldPriority,
    FilingStatus,
    FormType,
    FTWilliamsComparisonField,
    FTWFieldDecision,
    FTWilliamsEditCheckIssue,
    FTWilliamsManualMatchRequest,
    FTWilliamsBrokerMatchesRequest,
    FTWilliamsScheduleABrokerRowsRequest,
    FTWilliamsOperationDiagnostic,
    FTWilliamsPlanLookup,
    FTWilliamsPlanLookupStatus,
    FTWilliamsPlanMapping,
    FTWilliamsPlanYearResolution,
    FTWilliamsQueryRequest,
    FTWilliamsQueryState,
    FTWilliamsReview,
    FTWilliamsReviewStatus,
    FTWilliamsUpdateReceipt,
    ScheduleAContractType,
    SourceEvidence,
    ScheduleABrokerMatch,
    ScheduleABrokerRow,
    ScheduleABrokerRosterReview,
    FTWilliamsScheduleAContractTypeRequest,
    FTWilliamsScheduleAMatchRequest,
    FTWilliamsSendUpdateRequest,
    FTWilliamsStatusItem,
    ReviewEvent,
)
from app.repositories import get_repository
from app.services.error_normalizer import normalize_client_error
from app.services.field_rule_admin import FieldRuleService
from app.services.field_rules import is_retired_field
from app.services.ftwilliams import FTWilliamsService
from app.services.ftwilliams_contract import (
    FTWFieldValidationIssue,
    FTWPayloadValidationError,
    ftw_expected_format,
    normalize_ftw_update_value,
)
from app.services.ftwilliams_schema import FTWilliamsSchemaService
from app.services.ftwilliams_failures import classify_ftwilliams_failure, failure_issue_groups
from app.services.storage import StorageService
from app.services.ftwilliams_tags import (
    FORM_5500_CURRENT_TAGS_BY_RULE,
    FORM_5500_TAGS_BY_RULE,
    FORM_5500_UPDATE_TAGS_BY_RULE,
    SCHEDULE_A_CURRENT_TAGS_BY_RULE,
    SCHEDULE_A_TAGS_BY_RULE,
    canonical_carrier_legal_name,
    normalize_compare_value,
    resolve_ftw_current_tag,
    resolve_ftw_current_value,
    resolve_ftw_tag,
    resolve_ftw_update_tag,
    values_meaningfully_different,
)
from app.services.schedule_a_classification import (
    ScheduleAClassification,
    apply_schedule_a_classification,
    classify_schedule_a_fields,
    classify_schedule_a_current,
    filter_schedule_a_fields_for_contract_type,
    schedule_a_contract_type_allows_rule,
)
from app.services.schedule_a_broker_matching import (
    current_schedule_a_broker_rows,
    match_schedule_a_brokers,
    resolved_schedule_a_broker_rows,
)
from app.services.xml_builder import (
    build_single_document_update_xml,
    build_schedule_a_records_update_xml,
    combine_ftw_update_xml,
    schedule_a_broker_multipart_rows,
    schedule_a_broker_update_values,
    schedule_a_broker_replacement_expectation,
    schedule_a_replacement_data_gaps,
    update_values_for_form,
    sponsor_locality_component_repair,
)


_CURRENT_DATA_SNAPSHOT_CACHE: dict[tuple[str, ...], tuple[float, dict]] = {}
_CURRENT_DATA_SNAPSHOT_INFLIGHT: dict[tuple[str, ...], asyncio.Task] = {}
_PLAN_LOOKUP_CACHE: dict[tuple[str, ...], tuple[float, FTWilliamsPlanLookup]] = {}
_PLAN_LOOKUP_INFLIGHT: dict[tuple[str, ...], asyncio.Task] = {}
_FTW_UPDATE_LOCKS: dict[tuple[str, ...], asyncio.Lock] = {}


def clear_ftw_current_snapshot_cache() -> None:
    """Clear process-local FT Williams plan and current-data snapshots."""
    _CURRENT_DATA_SNAPSHOT_CACHE.clear()
    _CURRENT_DATA_SNAPSHOT_INFLIGHT.clear()
    _PLAN_LOOKUP_CACHE.clear()
    _PLAN_LOOKUP_INFLIGHT.clear()


def _is_source_less_zero_default(field: ExtractedField) -> bool:
    """Treat an unsourced parser default of zero as missing, not extracted data."""
    from app.services.schedule_a_classification import NONEXPERIENCE_ZERO_RULES
    from app.services.single_value_policy import informational_validation

    if (
        field.status in {ExtractedFieldStatus.EDITED, ExtractedFieldStatus.IGNORED}
        or field.keep_current_context
        or re.search(r"reviewer|manual|client[- ]approved|the client approved", field.status_reason or "", re.I)
        or any(
            validation.status == "PASS"
            and re.search(r"client[- ]approved|the client approved", validation.reason or "", re.I)
            for validation in field.validation_results
        )
    ):
        return False
    if str(field.source_text or "").strip() or field.page is not None:
        return False
    if any(validation.status == "ERROR" and not informational_validation(validation)
           for validation in field.validation_results):
        return False
    # This known classification fallback contains no extracted amount. Omitting
    # its optional update does not accept a classification or approve evidence.
    unwritten_classification_default = (
        field.form_type == FormType.SCHEDULE_A
        and field.mapped_rule_key in NONEXPERIENCE_ZERO_RULES
        and field.status == ExtractedFieldStatus.LOW_CONFIDENCE
        and not str(field.value or "").strip()
        and str(field.proposed_value or "").strip() in {"0", "0.00"}
        and field.status_reason == (
            "Automatically derived as zero for a nonexperience-rated Schedule A, but needs Review "
            "because page-level classification evidence is missing or uncertain."
        )
    )
    if not unwritten_classification_default and not re.search(r'\bdefault\b', str(field.status_reason or ''), re.I):
        # An explicit extracted zero is a value. Missing provenance alone does
        # not establish that the parser invented it.
        return False
    text = re.sub(r"[$,\s]", "", str(field.proposed_value or field.value or ""))
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    try:
        return bool(text) and float(text) == 0
    except ValueError:
        return False


def _source_reports_no_broker_compensation(fields: list[ExtractedField]) -> bool:
    """Detect an explicit source-level zero for both commissions and fees."""
    by_rule = {str(field.mapped_rule_key or ""): field for field in fields}
    name = by_rule.get("schedule_a_part_i_3a_name_of_agent_broker_person")
    if name and str(name.proposed_value or name.value or "").strip():
        return False

    def explicit_zero(rule_key: str) -> bool:
        field = by_rule.get(rule_key)
        if not field or not (str(field.source_text or "").strip() or field.page is not None):
            return False
        text = re.sub(r"[$,\s]", "", str(field.proposed_value or field.value or ""))
        try:
            return bool(text) and float(text) == 0
        except ValueError:
            return False

    return explicit_zero("schedule_a_part_i_3b_amount_of_commissions") and explicit_zero(
        "schedule_a_part_i_3c_amount_of_fees"
    )


class FTWilliamsReviewService:
    def __init__(self, ftwilliams: FTWilliamsService | None = None):
        self.ftwilliams = ftwilliams or FTWilliamsService()

    @staticmethod
    def _has_changed_comparison_fields(fields: list[FTWilliamsComparisonField]) -> bool:
        return any(field.changed for field in fields)

    @staticmethod
    def _edit_check_issue_key(issue: FTWilliamsEditCheckIssue) -> tuple[str, ...]:
        fallback_message = re.sub(r"\s+", " ", str(issue.message or "")).strip().upper()
        field_identity = str(issue.field_line or issue.field_label or fallback_message).strip().upper()
        return (
            str(issue.code or "").strip().upper(),
            str(issue.form_type or "").strip().upper(),
            str(issue.status_type or "").strip().upper(),
            str(issue.schedule_seq_no or "").strip(),
            field_identity,
        )

    @classmethod
    def _classify_edit_check_result(cls, review: FTWilliamsReview) -> None:
        baseline = list(review.edit_check_baseline_issues or [])
        final = list(review.edit_check_final_issues or [])
        baseline_by_key = {cls._edit_check_issue_key(issue): issue for issue in baseline}
        final_by_key = {cls._edit_check_issue_key(issue): issue for issue in final}
        review.edit_check_new_issues = [
            issue for key, issue in final_by_key.items() if key not in baseline_by_key
        ]
        review.edit_check_resolved_issues = [
            issue for key, issue in baseline_by_key.items() if key not in final_by_key
        ]

        if review.edit_check_final_success is None:
            review.edit_check_validation_status = "NOT_RUN"
        elif review.edit_check_final_success:
            review.edit_check_validation_status = "RESOLVED" if baseline else "CLEAN"
        elif not final:
            review.edit_check_validation_status = "CHECK_UNAVAILABLE"
        elif review.edit_check_baseline_success is False and not baseline:
            review.edit_check_validation_status = "CANNOT_COMPARE"
        elif review.edit_check_new_issues:
            review.edit_check_validation_status = "NEW_ISSUES"
        elif review.edit_check_resolved_issues:
            review.edit_check_validation_status = "IMPROVED"
        else:
            review.edit_check_validation_status = "EXISTING_ISSUES"

    async def prepare_review(
        self,
        filing_id: str,
        send_queries: bool = False,
        *,
        reuse_current_snapshot: bool = False,
        apply_automatic_derivations: bool = True,
        preloaded: tuple | None = None,
        verified_group_target: str | None = None,
    ) -> FTWilliamsReview:
        repo = get_repository()
        if preloaded is None:
            published_rules = await FieldRuleService(repo).published_rules()
            filing = await repo.get_filing(filing_id)
            if not filing:
                raise ValueError("Filing not found")
            fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
            existing_review = await repo.get_ftwilliams_review(filing_id)
        else:
            filing, fields, published_rules, existing_review = preloaded
            if not filing or filing.id != filing_id:
                raise ValueError("Filing not found")

        from app.services.schedule_a_group_workflow import assert_group_current,prepare_group_reviews
        await assert_group_current(filing,repo)
        if filing.schedule_a_grouping_state=='PREPARING':
            from app.services.schedule_a_group_workflow import create_schedule_a_groups
            await create_schedule_a_groups(repo,filing_id)
            filing=await repo.get_filing(filing_id) or filing
        if filing.schedule_a_group_ids:
            return await prepare_group_reviews(repo,filing,self,send_queries=send_queries)

        from app.services.worksheet_phone_source import recover_missing_phone
        filing, fields = await recover_missing_phone(repo,filing,fields,published_rules)
        from app.services.worksheet_participant_source import recover_stored_participants
        filing, fields = await recover_stored_participants(repo, filing, fields)
        from app.services.stored_scalar_review import recheck_stored_scalars
        filing, fields = await recheck_stored_scalars(repo, filing, fields)
        from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
        filing, fields = await verify_stored_schedule_a_source(repo, filing, fields)
        if filing.schedule_a_group_ids:
            return await prepare_group_reviews(repo,filing,self,send_queries=send_queries)
        original_fields = list(fields)
        automatic_field_state = self._automatic_field_state(fields)
        from app.services.source_contract_formatting import normalize_source_contract_fields,refresh_restored_automatic_proposal
        selected_target=existing_review.schedule_a_match if existing_review else None
        explicit_new_target=bool(selected_target and selected_target.get('create_new')
            and (selected_target.get('new_target_confirmed') or selected_target.get('source') in {'MANUAL','NEW_SCHEDULE_A'}))
        if not explicit_new_target and filing.automation_status != 'COMPLETED':
            fields=normalize_source_contract_fields(fields)
            existing_review=refresh_restored_automatic_proposal(existing_review,fields)
        existing_review = self._discard_unsubmitted_auto_new_target_after_source_change(existing_review,fields)

        query_payload_base = self._query_payload_base()
        configured = bool(self.ftwilliams.status()["configured"])
        if reuse_current_snapshot and send_queries:
            plan_lookup = await self._shared_plan_lookup(
                filing,
                fields,
                configured=configured,
            )
        else:
            plan_lookup = await self._prepare_plan_lookup(
                filing,
                fields,
                send_queries=send_queries,
                configured=configured,
            )
        if (
            not send_queries
            and existing_review
            and existing_review.plan_lookup
            and self._should_preserve_authoritative_plan_lookup(plan_lookup, existing_review.plan_lookup)
        ):
            plan_lookup = deepcopy(existing_review.plan_lookup)
        if send_queries and plan_lookup.status == FTWilliamsPlanLookupStatus.MATCHED and existing_review and plan_lookup.year:
            previous_years = {year for year in (existing_review.year, existing_review.comparison_year) if year}
            if previous_years - {plan_lookup.year}:
                if existing_review.active_failure or existing_review.update_remaining_count or (
                    existing_review.failure_dismissed_at is None and existing_review.status in {
                        FTWilliamsReviewStatus.UPDATE_FAILED, FTWilliamsReviewStatus.UPDATE_UNKNOWN,
                    }
                ):
                    raise ValueError("Resolve the previous FT Williams update before changing the filing year.")
                # Current values, manual sequence choices, and payloads only
                # apply to the filing year for which they were prepared.
                existing_review = None
        review_identity_base = self._merge_plan_lookup_identity(query_payload_base, plan_lookup)
        current_query_payload_base = self._current_query_payload_identity(query_payload_base, plan_lookup)
        query_request_xmls: list[str] = []
        query_response_xmls: list[str] = []
        form_5500_current: dict[str, str] = {}
        schedule_a_current: dict[str, str] = {}
        matched_schedule_a: FTWilliamsStatusItem | None = None
        automatic_schedule_a_match: dict | None = None
        invalidate_automatic_create = False
        schedule_a_candidates: list[dict] = []
        schedule_a_records: list[dict] = []
        error_message: str | None = self._authoritative_plan_lookup_error(plan_lookup)
        current_query_success = False
        current_query_complete: bool | None = None
        current_query_failed = False
        current_year_exists = False
        bring_forward_required = False
        form_5500_missing = False
        comparison_year: str | None = None
        comparison_year_source: str | None = None
        create_new_schedule_a = bool((existing_review.schedule_a_match or {}).get("create_new")) if existing_review else False
        new_schedule_desc = str((existing_review.schedule_a_match or {}).get("schedule_desc") or "").strip() if create_new_schedule_a else None
        schedule_a_broker_rows = self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows)
        schedule_a_worksheet_summaries = self._normalized_schedule_a_worksheet_summaries(filing.schedule_a_worksheet_summaries)
        legacy_active_failure = bool(
            existing_review
            and existing_review.failure_dismissed_at is None
            and existing_review.status in {
                FTWilliamsReviewStatus.UPDATE_FAILED,
                FTWilliamsReviewStatus.UPDATE_UNKNOWN,
            }
        )
        active_failure = bool(existing_review and (existing_review.active_failure or legacy_active_failure))

        if apply_automatic_derivations and not active_failure:
            from app.services.schedule_a_retained_period import refresh_retained_policy_end

            fields = await refresh_retained_policy_end(repo, filing, fields)
            original_fields = list(fields)
            automatic_field_state = self._automatic_field_state(fields)

        if not send_queries and existing_review:
            query_request_xmls.extend([existing_review.query_request_xml] if existing_review.query_request_xml else [])
            query_response_xmls.extend([existing_review.query_response_xml] if existing_review.query_response_xml else [])
            form_5500_current = dict(existing_review.form_5500_current_values) or self._review_current_values(
                existing_review,
                FormType.FORM_5500,
            )
            schedule_a_current = dict(existing_review.schedule_a_current_values) or self._review_current_values(
                existing_review,
                FormType.SCHEDULE_A,
            )
            schedule_a_candidates = list(existing_review.schedule_a_candidates or [])
            schedule_a_records = list(existing_review.schedule_a_records or [])
            current_query_success = existing_review.current_query_success
            current_query_complete = existing_review.current_query_complete
            current_year_exists = existing_review.current_year_exists
            bring_forward_required = existing_review.bring_forward_required
            form_5500_missing = existing_review.query_state == FTWilliamsQueryState.FORM_5500_MISSING
            comparison_year = existing_review.comparison_year
            comparison_year_source = existing_review.comparison_year_source

        if send_queries:
            if not configured:
                error_message = "FT Williams endpoint and KeyID must be configured before querying current FTW values."
            elif not self._has_current_query_inputs(current_query_payload_base):
                error_message = (
                    plan_lookup.error_message
                    or "FT Williams current-data query needs CustomerID/PlanID or FTWCustomerID/FTWPlanID plus filing year."
                )
            else:
                query_result = await self._query_current_values_for_target_year(
                    fields,
                    current_query_payload_base,
                    existing_review,
                    reuse_current_snapshot=reuse_current_snapshot,
                    source_group_benefit=filing.schedule_a_source_group.benefit if filing.schedule_a_source_group else None,
                    **({'verified_group_target':verified_group_target} if verified_group_target else {}),
                )
                if query_result.get('invalidate_automatic_create') and not query_result.get('automatic_schedule_a_match'):
                    invalidate_automatic_create=True
                    create_new_schedule_a=False
                    new_schedule_desc=None
                query_request_xmls.extend(query_result["query_request_xmls"])
                query_response_xmls.extend(query_result["query_response_xmls"])
                form_5500_current = query_result["form_5500_current"]
                schedule_a_current = query_result["schedule_a_current"]
                matched_schedule_a = query_result["matched_schedule_a"]
                automatic_schedule_a_match = query_result.get("automatic_schedule_a_match")
                if automatic_schedule_a_match:
                    create_new_schedule_a = True
                    new_schedule_desc = str(automatic_schedule_a_match.get("schedule_desc") or "").strip() or None
                if create_new_schedule_a and matched_schedule_a:
                    # FT Williams assigned a sequence to the record created by
                    # an earlier accepted request. Continue with that record;
                    # never append the same Schedule A again on retry.
                    create_new_schedule_a = False
                    new_schedule_desc = None
                schedule_a_candidates = query_result["schedule_a_candidates"]
                schedule_a_records = query_result["schedule_a_records"]
                error_message = query_result["error_message"]
                current_query_success = query_result["current_query_success"]
                current_query_complete = query_result["current_query_complete"]
                current_query_failed = query_result["current_query_failed"]
                current_year_exists = query_result["current_year_exists"]
                bring_forward_required = query_result["bring_forward_required"]
                form_5500_missing = query_result["form_5500_missing"]
                comparison_year = query_result["comparison_year"]
                comparison_year_source = query_result["comparison_year_source"]
                recovery_required = bool(
                    active_failure
                    and bring_forward_required
                    and existing_review
                    and existing_review.schedule_a_records
                    and self._matches_snapshot_target(existing_review, current_query_payload_base)
                )
                if (
                    (current_query_failed or recovery_required)
                    and existing_review
                    and self._review_has_valid_current_snapshot(existing_review)
                ):
                    form_5500_current = dict(existing_review.form_5500_current_values)
                    schedule_a_current = dict(existing_review.schedule_a_current_values)
                    schedule_a_candidates = list(existing_review.schedule_a_candidates or [])
                    schedule_a_records = list(existing_review.schedule_a_records or [])
                    current_query_success = False
                    current_query_complete = False
                    current_year_exists = existing_review.current_year_exists
                    bring_forward_required = False
                    comparison_year = existing_review.comparison_year
                    comparison_year_source = existing_review.comparison_year_source
                    if recovery_required:
                        current_query_failed = True
                        error_message = (
                            "FT Williams no longer returns the previously loaded current-year Schedule A records. "
                            "The pre-update snapshot is preserved. Contact support for recovery before continuing."
                        )
                    else:
                        preservation_note = "FT Williams current data could not be refreshed; the last valid snapshot was preserved for safety."
                        error_message = "; ".join(filter(None, [preservation_note, error_message]))

        schedule_destination_missing = (bring_forward_required and not active_failure) or invalidate_automatic_create
        if schedule_destination_missing:
            # The saved sequence or create-new choice was prepared against a
            # schedule inventory that the current-year query no longer returns.
            create_new_schedule_a = False
            new_schedule_desc = None

        selected_schedule_desc = None
        if matched_schedule_a:
            selected_schedule_desc = matched_schedule_a.query_results.get("ScheduleDesc") or matched_schedule_a.query_results.get("SCHEDULE_DESC")
        elif create_new_schedule_a:
            selected_schedule_desc = new_schedule_desc
        elif not schedule_destination_missing and existing_review and existing_review.schedule_a_match:
            selected_schedule_desc = str(
                existing_review.schedule_a_match.get("schedule_desc")
                or existing_review.schedule_a_match.get("description")
                or existing_review.schedule_a_match.get("ScheduleDesc")
                or ""
            ).strip()
        # Carrier legal-name cleanup is a field-level safety normalization and
        # must run even when no existing Schedule A matched. Otherwise a clear
        # ``DBA``/affiliate suffix can block creation of the correct new record.
        fields = self._fields_with_canonical_carrier_legal_name(fields)
        if apply_automatic_derivations:
            if (current_query_success and current_query_complete and schedule_a_current
                    and not bring_forward_required and not active_failure):
                from app.services.schedule_a_printed_totals import refresh_verified_totals
                before_refresh = self._automatic_field_state(fields)
                fields = await refresh_verified_totals(repo, filing, fields, schedule_a_current)
                automatic_field_state.update({
                    field_id: state for field_id, state in self._automatic_field_state(fields).items()
                    if state != before_refresh.get(field_id)
                })
            fields = self._fields_with_schedule_a_summary_override(fields, schedule_a_worksheet_summaries, selected_schedule_desc)
            fields = self._fields_with_plan_worksheet_identity(fields, schedule_a_worksheet_summaries)
            fields = self._fields_with_confirmed_various_bundle(
                fields,
                schedule_a_worksheet_summaries,
                schedule_a_current,
            )
        schedule_a_broker_rows = self._broker_rows_for_schedule_desc(
            schedule_a_broker_rows,
            selected_schedule_desc,
            self._field_value_by_rule(fields, "schedule_a_part_i_1d_contract_policy_number"),
        )
        schedule_a_broker_rows = self._apply_legacy_broker_field_edits(schedule_a_broker_rows, fields)

        ftw_editability = self._ftw_editability_status(form_5500_current)
        if ftw_editability["editable"] is None and existing_review and not send_queries:
            ftw_editability = {
                "editable": existing_review.ftw_editable,
                "locked_status": existing_review.ftw_locked_status,
                "signed_status": existing_review.ftw_signed_status,
                "filing_status": existing_review.ftw_filing_status,
            }
        if ftw_editability["editable"] is False:
            status_summary = ", ".join(
                filter(
                    None,
                    [
                        f"lock status: {ftw_editability['locked_status']}" if ftw_editability["locked_status"] else None,
                        f"signed status: {ftw_editability['signed_status']}" if ftw_editability["signed_status"] else None,
                        f"filing status: {ftw_editability['filing_status']}" if ftw_editability["filing_status"] else None,
                    ],
                )
            )
            lock_message = (
                "FT Williams reports this Form 5500 as locked and not editable"
                f" ({status_summary}). Use Amend Filing in FT Williams, then query current data again."
            )
            error_message = "; ".join(filter(None, [error_message, lock_message]))

        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        shared_target = review_identity_base | self._identity_from_status(matched_schedule_a)
        fields = await SharedWorksheetDecisions(repo).apply(filing,fields,shared_target,
            form_5500_current,schedule_a_current,current_complete=current_query_success and current_query_complete is True)
        plan_year_conflict = self._plan_year_conflict(fields, form_5500_current, schedule_a_current)
        plan_year_resolution = self._effective_plan_year_resolution(
            existing_review,
            fields,
            form_5500_current,
            schedule_a_current,
        )
        plan_year_resolution = plan_year_resolution or next((f.shared_year_resolution for f in fields if f.shared_year_resolution),None)
        plan_year_update_confirmed = plan_year_resolution is not None
        form_5500_block_reason = None if plan_year_update_confirmed else self._form_5500_update_block_reason(fields, form_5500_current)
        schedule_a_block_reason = None if plan_year_update_confirmed else self._schedule_a_update_block_reason(fields, schedule_a_current)
        if form_5500_block_reason:
            error_message = "; ".join(filter(None, [error_message, form_5500_block_reason]))
        if schedule_a_block_reason:
            error_message = "; ".join(filter(None, [error_message, schedule_a_block_reason]))
        fields = [field.model_copy(deep=True) for field in fields]
        candidate_form_5500_fields = self._safe_update_fields(fields, FormType.FORM_5500, form_5500_current)
        safe_form_5500_fields = [] if form_5500_block_reason else candidate_form_5500_fields
        if apply_automatic_derivations:
            computed_contract_classification = apply_schedule_a_classification(
                fields,
                filing.schedule_a_classification_signals,
            )
            await self._persist_automatic_field_changes(repo, filing_id, automatic_field_state, fields)
        else:
            computed_contract_classification = classify_schedule_a_fields(
                fields,
                filing.schedule_a_classification_signals,
            )
        lincoln_contract = self._lincoln_reporting_unit_match(fields, schedule_a_current)
        if lincoln_contract:
            current_contract = schedule_a_current.get("InsContractNum") or schedule_a_current.get("INS_CONTRACT_NUM")
            fields = [
                field.model_copy(update={"proposed_value": current_contract}) if field is lincoln_contract else field
                for field in fields
            ]
        extracted_contract_classification = self._effective_schedule_a_classification(
            filing,
            computed_contract_classification,
            preserve_confirmed=not apply_automatic_derivations,
        )
        ftw_contract_classification = classify_schedule_a_current(schedule_a_current) if schedule_a_current else None
        contract_type_mismatch = bool(
            ftw_contract_classification
            and extracted_contract_classification.contract_type != ftw_contract_classification.contract_type
            and extracted_contract_classification.contract_type.value != "UNKNOWN"
            and ftw_contract_classification.contract_type.value != "UNKNOWN"
        )
        safe_schedule_a_fields = filter_schedule_a_fields_for_contract_type(
            self._safe_update_fields(
                fields,
                FormType.SCHEDULE_A,
                schedule_a_current,
                has_structured_schedule_a_brokers=bool(schedule_a_broker_rows) or filing.schedule_a_broker_roster is not None,
            ),
            extracted_contract_classification.contract_type,
            rules=published_rules,
        )
        comparison_fields = self._comparison_fields(
            fields,
            form_5500_current,
            schedule_a_current,
            # A filing-level safety block controls send readiness, not whether a
            # mapped field is writable. Keep supported decisions visible as
            # updates while the final payload remains locked by the block.
            update_fields=[*candidate_form_5500_fields, *safe_schedule_a_fields],
            schedule_a_contract_type=extracted_contract_classification.contract_type,
            worksheet_summaries=schedule_a_worksheet_summaries,
        )
        self._mark_plan_worksheet_conflicts(comparison_fields, fields, schedule_a_worksheet_summaries,
            verified_source_sha256=self._complete_roster_source_sha256(schedule_a_broker_rows,filing.schedule_a_broker_roster))
        self._mark_structured_broker_comparisons(comparison_fields, schedule_a_broker_rows, roster=filing.schedule_a_broker_roster)
        include_5500_update = not bring_forward_required and self._should_build_update_payload(send_queries, form_5500_current)
        include_schedule_a_update = not bring_forward_required and (
            self._should_build_update_payload(send_queries, schedule_a_current) or (
                create_new_schedule_a and send_queries
            )
        )
        existing_identity = self._identity_from_review(existing_review) if existing_review else {}
        fresh_group_unmatched=bool(filing.schedule_a_source_group and send_queries
            and current_query_complete is True and not current_query_failed and matched_schedule_a is None
            and existing_review and not existing_review.update_attempted_count and not active_failure
            and existing_review.status not in {FTWilliamsReviewStatus.UPDATE_SENT,FTWilliamsReviewStatus.UPDATE_FAILED,FTWilliamsReviewStatus.UPDATE_UNKNOWN})
        if not schedule_destination_missing and not fresh_group_unmatched and existing_review and existing_review.ftw_seq_no:
            existing_identity["ftw_seq_no"] = existing_review.ftw_seq_no
        identity = review_identity_base | existing_identity | self._identity_from_status(matched_schedule_a)
        broker_binding = self._broker_review_binding_identity(identity, create_new_schedule_a,
            new_schedule_desc, fields)
        broker_roster = bind_roster_review(schedule_a_broker_rows, filing.schedule_a_broker_roster, schedule_a_records, broker_binding,
            self._can_replace_broker_roster(schedule_a_broker_rows, schedule_a_records, identity.get("ftw_seq_no"), filing.schedule_a_broker_roster),
            source_context=self.source_context_sha256(filing))
        broker_matches, resolved_broker_rows = self._resolve_schedule_a_brokers(
            schedule_a_broker_rows,
            schedule_a_records,
            identity.get("ftw_seq_no"),
            existing_review.schedule_a_broker_matches if existing_review else [],
            create_new=create_new_schedule_a,
            broker_roster=broker_roster,
        )
        if not schedule_a_broker_rows and filing.schedule_a_broker_roster is None:
            broker_roster = None  # No broker replacement is proposed by a legacy field-only review.
        if filing.schedule_a_zero_payment_source:
            from app.services.schedule_a_sunlife_source import zero_payment_destination_review
            broker_roster=await zero_payment_destination_review(filing,fields,schedule_a_records,identity.get('ftw_seq_no'),
                create_new=create_new_schedule_a,current_complete=current_query_complete,fallback=broker_roster)
        broker_match_complete = broker_roster is None or (broker_roster.mode == 'REPLACE' or broker_roster.write_strategy == 'MERGE')
        broker_match_blocked = not broker_match_complete
        if broker_match_blocked:
            error_message = "; ".join(filter(None, [
                error_message,
                "Schedule A broker rows need confirmation before FT Williams can be updated.",
            ]))
        browser_customer_id = (
            plan_lookup.ftw_browser_customer_id
            or (existing_review.ftw_browser_customer_id if existing_review else None)
        )
        browser_plan_id = (
            plan_lookup.ftw_browser_plan_id
            or (existing_review.ftw_browser_plan_id if existing_review else None)
        )
        browser_mapping_confirmed = bool(
            plan_lookup.browser_mapping_confirmed
            or (existing_review.browser_mapping_confirmed if existing_review else False)
        )
        browser_identity = {
            **identity,
            "ftw_browser_customer_id": browser_customer_id,
            "ftw_browser_plan_id": browser_plan_id,
        }
        # Resolve audited no-write decisions before constructing either form's
        # payload. Updating only the comparison afterward leaves the original
        # replacement value in XML whenever another field keeps that form live.
        preservation_review = FTWilliamsReview(filing_id=filing_id, fields=comparison_fields, **identity)
        self._apply_preserved_current_decisions(filing, original_fields, preservation_review)
        verified_wire_ids = self._apply_verified_wire_equivalence(preservation_review, existing_review)
        kept_field_ids = {
            field.field_id for field in comparison_fields
            if field.decision == FTWFieldDecision.KEEP_CURRENT
        } | verified_wire_ids
        safe_form_5500_fields = [field for field in safe_form_5500_fields if field.id not in kept_field_ids]
        safe_schedule_a_fields = [field for field in safe_schedule_a_fields if field.id not in kept_field_ids]
        ftw_plan_url = self._ftw_plan_page_url(browser_identity, identity.get("year")) if bring_forward_required else None
        payload_validation_issues: list[FTWFieldValidationIssue] = []
        try:
            update_xml_5500 = build_single_document_update_xml(
                "DOL5500Data",
                safe_form_5500_fields if include_5500_update else [],
                FormType.FORM_5500,
                transaction_type="1",
                current_values=form_5500_current,
                **identity,
            )
        except FTWPayloadValidationError as exc:
            payload_validation_issues.extend(exc.issues)
            update_xml_5500 = ""
        try:
            update_xml_schedule_a = "" if bring_forward_required else self._build_schedule_a_update_xml(
                safe_schedule_a_fields if include_schedule_a_update else [],
                schedule_a_records,
                identity.get("ftw_seq_no"),
                identity,
                all_record_fields=(
                    self._schedule_a_plan_year_fields(safe_schedule_a_fields)
                    if plan_year_update_confirmed
                    else []
                ),
                schedule_update_blocked=bool(schedule_a_block_reason) or broker_match_blocked,
                add_new_schedule_a=create_new_schedule_a,
                new_schedule_desc=new_schedule_desc,
                schedule_a_broker_rows=resolved_broker_rows,
                form_5500_current_values=form_5500_current,
                replace_broker_roster=broker_roster is not None and broker_roster.mode == 'REPLACE',
                merge_broker_roster=broker_roster is not None and broker_roster.write_strategy == 'MERGE',
            )
        except FTWPayloadValidationError as exc:
            payload_validation_issues.extend(exc.issues)
            update_xml_schedule_a = ""
        if payload_validation_issues:
            validation_message = str(FTWPayloadValidationError(payload_validation_issues))
            error_message = "; ".join(filter(None, [error_message, validation_message]))
        proposed_xml = combine_ftw_update_xml(update_xml_5500, update_xml_schedule_a)
        await repo.update_filing(filing_id, {"proposed_xml": proposed_xml})

        preserve_verified_update = bool(
            existing_review
            and existing_review.status == FTWilliamsReviewStatus.UPDATE_SENT
            and existing_review.update_verification_attempted
            and existing_review.update_verification_success is not False
            and existing_review.update_remaining_count == 0
            and current_query_success
            and not active_failure
            and broker_match_complete
            # A verified prior write is only still verified when every current
            # comparison remains unchanged.  Conflicts deliberately have
            # ``update_included=False``; using that flag here hid a later
            # source correction behind the stale UPDATE_SENT outcome.
            and not self._has_changed_comparison_fields(comparison_fields)
        )
        preserved_update_outcome = self._reconcile_preserved_update_outcome(
            existing_review,
            comparison_fields,
            current_query_success=current_query_success,
        )
        preserve_update_outcome = bool(preserved_update_outcome)
        query_state = self._query_state(
            attempted=send_queries or bool(existing_review and existing_review.current_query_sent),
            success=current_query_success,
            bring_forward_required=bring_forward_required,
            form_5500_missing=form_5500_missing,
            plan_lookup=plan_lookup,
        )

        from app.services.schedule_a_group_workflow import source_group_matching_fields
        matching_fields=source_group_matching_fields(fields,filing.schedule_a_source_group.benefit if filing.schedule_a_source_group else None)
        review = FTWilliamsReview(
            schedule_a_attachment_count=existing_review.schedule_a_attachment_count if existing_review else None,
            decision_policy_version=POLICY_VERSION,
            update_progress=existing_review.update_progress if existing_review else 'PENDING',
            filing_id=filing_id,
            status=(
                FTWilliamsReviewStatus.UPDATE_SENT
                if preserve_verified_update
                else FTWilliamsReviewStatus.BRING_FORWARD_REQUIRED
                if bring_forward_required
                else FTWilliamsReviewStatus.CURRENT_QUERIED
                if current_query_success
                else FTWilliamsReviewStatus.PREVIEW_READY
            ),
            configured=configured,
            current_query_sent=send_queries or bool(existing_review and existing_review.current_query_sent),
            current_query_success=current_query_success,
            current_query_complete=current_query_complete,
            query_state=query_state,
            current_year_exists=current_year_exists,
            bring_forward_required=bring_forward_required,
            ftw_editable=ftw_editability["editable"],
            ftw_locked_status=ftw_editability["locked_status"],
            ftw_signed_status=ftw_editability["signed_status"],
            ftw_filing_status=ftw_editability["filing_status"],
            ftw_plan_url=ftw_plan_url,
            ftw_browser_customer_id=browser_customer_id,
            ftw_browser_plan_id=browser_plan_id,
            browser_mapping_confirmed=browser_mapping_confirmed,
            comparison_year=comparison_year,
            comparison_year_source=comparison_year_source,
            plan_year_conflict=plan_year_conflict,
            plan_year_resolution=plan_year_resolution,
            plan_year_resolution_begin=(existing_review.plan_year_resolution_begin if plan_year_resolution and existing_review else None),
            plan_year_resolution_end=(existing_review.plan_year_resolution_end if plan_year_resolution and existing_review else None),
            schedule_a_match=(
                self._schedule_match_payload_preserving_decision(matched_schedule_a, matching_fields, existing_review)
                if matched_schedule_a
                else automatic_schedule_a_match
                if automatic_schedule_a_match
                else (
                    (existing_review.schedule_a_match or None)
                    if existing_review and not schedule_destination_missing
                    and (
                        not send_queries
                        or current_query_failed
                        or str((existing_review.schedule_a_match or {}).get("source") or "").upper()
                        in {"MANUAL", "NEW_SCHEDULE_A", "AUTO_NEW_SCHEDULE_A"}
                    )
                    else None
                )
            ),
            schedule_a_candidates=schedule_a_candidates,
            schedule_a_records=schedule_a_records,
            schedule_a_broker_rows=schedule_a_broker_rows,
            schedule_a_broker_roster=broker_roster,
            schedule_a_broker_matches=broker_matches,
            schedule_a_broker_match_complete=broker_match_complete,
            schedule_a_worksheet_summaries=schedule_a_worksheet_summaries,
            schedule_a_contract_type=extracted_contract_classification.contract_type,
            schedule_a_contract_type_reason=extracted_contract_classification.reason,
            schedule_a_contract_type_confirmed=True,
            schedule_a_contract_type_confidence=extracted_contract_classification.confidence,
            schedule_a_contract_type_evidence=list(extracted_contract_classification.evidence),
            ftw_schedule_a_contract_type=ftw_contract_classification.contract_type if ftw_contract_classification else filing.ftw_schedule_a_contract_type,
            ftw_schedule_a_contract_type_reason=ftw_contract_classification.reason if ftw_contract_classification else filing.ftw_schedule_a_contract_type_reason,
            schedule_a_contract_type_mismatch=contract_type_mismatch,
            plan_lookup=plan_lookup,
            query_request_xml="\n\n".join(query_request_xmls) or None,
            query_response_xml="\n\n".join(query_response_xmls) or None,
            form_5500_current_values=form_5500_current,
            schedule_a_current_values=schedule_a_current,
            update_xml_5500=update_xml_5500,
            update_xml_schedule_a=update_xml_schedule_a,
            update_response_xml=(existing_review.update_response_xml if preserve_update_outcome else None),
            update_verification_attempted=(preserved_update_outcome["verification_attempted"] if preserve_update_outcome else False),
            update_verification_success=(preserved_update_outcome["verification_success"] if preserve_update_outcome else None),
            update_verification_mismatches=(list(existing_review.update_verification_mismatches or []) if preserve_update_outcome else []),
            update_verification_request_xml=(existing_review.update_verification_request_xml if preserve_update_outcome else None),
            update_verification_response_xml=(existing_review.update_verification_response_xml if preserve_update_outcome else None),
            update_readback_observations=(list(existing_review.update_readback_observations) if preserve_update_outcome else []),
            schedule_a_restore_attempted=(existing_review.schedule_a_restore_attempted if preserve_update_outcome else False),
            schedule_a_restore_success=(existing_review.schedule_a_restore_success if preserve_update_outcome else None),
            schedule_a_restore_response_xml=(existing_review.schedule_a_restore_response_xml if preserve_update_outcome else None),
            schedule_a_restore_verification_request_xml=(existing_review.schedule_a_restore_verification_request_xml if preserve_update_outcome else None),
            schedule_a_restore_verification_response_xml=(existing_review.schedule_a_restore_verification_response_xml if preserve_update_outcome else None),
            schedule_a_restore_verification_mismatches=(list(existing_review.schedule_a_restore_verification_mismatches or []) if preserve_update_outcome else []),
            update_attempted_count=(preserved_update_outcome["attempted_count"] if preserve_update_outcome else 0),
            update_confirmed_count=(preserved_update_outcome["confirmed_count"] if preserve_update_outcome else 0),
            update_remaining_count=(preserved_update_outcome["remaining_count"] if preserve_update_outcome else 0),
            update_results=(preserved_update_outcome["results"] if preserve_update_outcome else []),
            update_receipt=(existing_review.update_receipt if preserve_update_outcome else None),
            update_retry_count=(existing_review.update_retry_count if preserve_update_outcome else 0),
            update_diagnostics=list(existing_review.update_diagnostics or []) if existing_review else [],
            schema_validation_results=(
                list(existing_review.schema_validation_results or []) if existing_review else []
            ),
            schema_validation_blocked=(
                bool(existing_review.schema_validation_blocked) if existing_review else False
            ),
            query_access_verified=bool(
                current_query_success and current_query_complete is not False
            ),
            update_access_status=(
                existing_review.update_access_status if existing_review else "NOT_ATTEMPTED"
            ),
            edit_check_baseline_request_xml=(
                existing_review.edit_check_baseline_request_xml if existing_review else None
            ),
            edit_check_baseline_response_xml=(
                existing_review.edit_check_baseline_response_xml if existing_review else None
            ),
            edit_check_baseline_success=(
                existing_review.edit_check_baseline_success if existing_review else None
            ),
            edit_check_baseline_issues=(
                list(existing_review.edit_check_baseline_issues or []) if existing_review else []
            ),
            edit_check_request_xml=(
                existing_review.edit_check_request_xml if existing_review else None
            ),
            edit_check_response_xml=(
                existing_review.edit_check_response_xml if existing_review else None
            ),
            edit_check_final_success=(
                existing_review.edit_check_final_success if existing_review else None
            ),
            edit_check_final_issues=(
                list(existing_review.edit_check_final_issues or []) if existing_review else []
            ),
            edit_check_validation_status=(
                existing_review.edit_check_validation_status if existing_review else "NOT_RUN"
            ),
            edit_check_new_issues=(
                list(existing_review.edit_check_new_issues or []) if existing_review else []
            ),
            edit_check_resolved_issues=(
                list(existing_review.edit_check_resolved_issues or []) if existing_review else []
            ),
            audit_pdf_status=(existing_review.audit_pdf_status if existing_review else "NOT_REQUESTED"),
            audit_pdf_key=(existing_review.audit_pdf_key if existing_review else None),
            audit_pdf_bucket=(existing_review.audit_pdf_bucket if existing_review else None),
            audit_pdf_local_path=(existing_review.audit_pdf_local_path if existing_review else None),
            audit_pdf_sha256=(existing_review.audit_pdf_sha256 if existing_review else None),
            audit_pdf_created_at=(existing_review.audit_pdf_created_at if existing_review else None),
            audit_pdf_error=(existing_review.audit_pdf_error if existing_review else None),
            error_message=error_message,
            client_error=self._normalize_review_error(error_message, comparison_fields),
            active_failure=active_failure,
            active_failure_reason=(
                existing_review.active_failure_reason or existing_review.error_message
                if active_failure and existing_review
                else None
            ),
            active_failure_client_error=(
                existing_review.active_failure_client_error
                or existing_review.client_error
                or self._normalize_review_error(
                    existing_review.active_failure_reason or existing_review.error_message,
                    comparison_fields,
                )
                if active_failure and existing_review
                else None
            ),
            active_failure_at=(existing_review.active_failure_at or existing_review.updated_at if active_failure and existing_review else None),
            failure_dismissed_at=(existing_review.failure_dismissed_at if existing_review else None),
            failure_dismissed_reason=(existing_review.failure_dismissed_reason if existing_review else None),
            fields=comparison_fields,
            **identity,
        )
        review.source_context_sha256 = preservation_review.source_context_sha256
        self._mark_broker_review_destination(review, fields)
        decision_counts = self._review_decision_count_updates(review)
        review = review.model_copy(update=decision_counts)
        validation_history = bool(existing_review and await repo.validation_hold_for_filing(filing_id))
        if validation_history:
            # Validation refreshes the comparison, not the historical send.
            # In particular, legacy NO_CHANGE completions have no receipt or
            # per-field send results; rebuilding them must not erase history.
            review = review.model_copy(update={key: deepcopy(getattr(existing_review, key)) for key in (
                'update_receipt', 'update_attempted_count', 'update_confirmed_count',
                'update_remaining_count', 'update_results', 'update_retry_count',
                'update_response_xml', 'update_verification_attempted',
                'update_verification_success', 'update_verification_mismatches',
                'update_verification_request_xml', 'update_verification_response_xml',
                'update_readback_observations',
            )})
        review = await repo.upsert_ftwilliams_review(review)
        filing_contract_updates = {
            "schedule_a_contract_type": extracted_contract_classification.contract_type,
            "schedule_a_contract_type_reason": extracted_contract_classification.reason,
            "schedule_a_contract_type_confirmed": True,
            "schedule_a_contract_type_confidence": extracted_contract_classification.confidence,
            "schedule_a_contract_type_evidence": list(extracted_contract_classification.evidence),
        }
        classification_relevant_fields = filter_schedule_a_fields_for_contract_type(
            fields,
            extracted_contract_classification.contract_type,
            rules=published_rules,
        )
        filing_contract_updates |= self._review_field_count_updates(fields, classification_relevant_fields)
        filing_contract_updates |= decision_counts
        filing_contract_updates |= self.verified_outcome_summary(review)
        if validation_history:
            filing_contract_updates |= {key: getattr(filing, key) for key in (
                'verified_update_count', 'verified_update_at', 'verified_update_action',
                'verified_receipt_id', 'approved_at', 'automation_completed_at',
            )}
        if ftw_contract_classification:
            filing_contract_updates |= {
                "ftw_schedule_a_contract_type": ftw_contract_classification.contract_type,
                "ftw_schedule_a_contract_type_reason": ftw_contract_classification.reason,
            }
        await repo.update_filing(filing_id, filing_contract_updates)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_REVIEW_PREPARED",
                message="FT Williams side-by-side comparison prepared.",
                details={
                    "send_queries": send_queries,
                    "current_query_success": current_query_success,
                    "current_year_exists": current_year_exists,
                    "bring_forward_required": bring_forward_required,
                    "plan_lookup_status": plan_lookup.status,
                    "field_count": len(comparison_fields),
                    "error": error_message,
                },
            )
        )
        return review

    async def apply_manual_plan_match(self, filing_id: str, payload: FTWilliamsManualMatchRequest) -> FTWilliamsReview:
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
        identifiers = await self._plan_lookup_identifiers(fields, filing)
        company_employer_id = identifiers.get("company_employer_id")
        plan_number = identifiers.get("plan_number")
        if not company_employer_id or not plan_number:
            raise ValueError("Manual FT Williams match needs extracted sponsor EIN and plan number first.")

        identity = self._manual_identity(payload)
        if not self._has_plan_identity(identity):
            raise ValueError("Enter CustomerID/PlanID or FTWCustomerID/FTWPlanID before saving the FT Williams match.")

        plan_name_key = self._plan_name_key(identifiers.get("plan_name"))
        existing_mapping = await repo.get_ftwilliams_plan_mapping(
            company_employer_id,
            plan_number,
            plan_name_key,
        )
        browser_customer_id, browser_plan_id = self._manual_browser_identity(payload)
        browser_mapping_confirmed_at = None
        if browser_customer_id and browser_plan_id:
            browser_mapping_confirmed = True
            browser_mapping_confirmed_at = datetime.utcnow()
        else:
            browser_customer_id = existing_mapping.ftw_browser_customer_id if existing_mapping else None
            browser_plan_id = existing_mapping.ftw_browser_plan_id if existing_mapping else None
            browser_mapping_confirmed = bool(existing_mapping and existing_mapping.browser_mapping_confirmed)
            browser_mapping_confirmed_at = (
                existing_mapping.browser_mapping_confirmed_at if existing_mapping else None
            )

        mapping = FTWilliamsPlanMapping(
            company_employer_id=company_employer_id,
            plan_number=plan_number,
            year=self._normalize_year(payload.year or identifiers.get("year")),
            plan_name=identifiers.get("plan_name"),
            plan_name_key=plan_name_key,
            sponsor_name=identifiers.get("sponsor_name"),
            ftw_browser_customer_id=browser_customer_id,
            ftw_browser_plan_id=browser_plan_id,
            browser_mapping_confirmed=browser_mapping_confirmed,
            browser_mapping_confirmed_at=browser_mapping_confirmed_at,
            **identity,
        )
        await repo.upsert_ftwilliams_plan_mapping(mapping)
        review = await self.prepare_review(filing_id, send_queries=False)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_MANUAL_MATCH_SAVED",
                message="Manual FT Williams plan match saved for extracted EIN and plan number.",
                details={"company_employer_id": company_employer_id, "plan_number": plan_number, **identity},
            )
        )
        return review

    async def resolve_plan_year_conflict(
        self,
        filing_id: str,
        resolution: FTWilliamsPlanYearResolution | str,
    ) -> FTWilliamsReview:
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        review = await repo.get_ftwilliams_review(filing_id)
        if not review or not review.current_query_success:
            raise ValueError("Query current FT Williams values before resolving the plan year conflict.")
        old_target = (review.ftw_customer_id,review.ftw_plan_id,review.year,review.ftw_seq_no)
        review = await self.prepare_review(filing_id,send_queries=True,reuse_current_snapshot=False,
            apply_automatic_derivations=False)
        if (review.current_query_complete is not True or not review.current_query_success
                or old_target != (review.ftw_customer_id,review.ftw_plan_id,review.year,review.ftw_seq_no)):
            raise ValueError('The current plan-year comparison changed or is incomplete. Review the fresh values before deciding.')
        try:
            selected_resolution = FTWilliamsPlanYearResolution(str(getattr(resolution, "value", resolution)))
        except ValueError as exc:
            raise ValueError("Choose either the Plan Worksheet dates or the current FT Williams dates.") from exc

        fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
        worksheet_begin = self._field_value_by_rule(fields, "form_5500_part_i_6_plan_year_beginning_date")
        worksheet_end = self._field_value_by_rule(fields, "form_5500_part_i_7_plan_year_ending_date")
        if selected_resolution == FTWilliamsPlanYearResolution.USE_WORKSHEET:
            selected_begin, selected_end = worksheet_begin, worksheet_end
            reason = "Plan year confirmed from the Plan Worksheet."
        else:
            selected_begin = review.form_5500_current_values.get("PlanYearBeginDate")
            selected_end = review.form_5500_current_values.get("PlanYearEndDate")
            reason = "Plan year confirmed from current FT Williams values."
        if not selected_begin or not selected_end:
            raise ValueError("Both plan year beginning and ending dates are required before resolving this conflict.")
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        shared_year_snapshot = SharedWorksheetDecisions.capture_year(filing,fields,review,
            selected_resolution,selected_begin,selected_end)

        field_by_rule = {str(field.mapped_rule_key or ""): field for field in fields}
        missing_fields: list[ExtractedField] = []
        for rule_key, label, form_type, selected_value in (
            ("form_5500_part_i_6_plan_year_beginning_date", "6. Plan Year Beginning Date", FormType.FORM_5500, selected_begin),
            ("form_5500_part_i_7_plan_year_ending_date", "7. Plan Year Ending Date", FormType.FORM_5500, selected_end),
            ("schedule_a_part_iv_4d_plan_year_beginning_date", "4d. Plan Year Beginning Date", FormType.SCHEDULE_A, selected_begin),
            ("schedule_a_part_iv_4e_plan_year_ending_date", "4e. Plan Year Ending Date", FormType.SCHEDULE_A, selected_end),
        ):
            if rule_key in field_by_rule:
                continue
            missing_fields.append(
                ExtractedField(
                    filing_id=filing_id,
                    source_field_name=label,
                    normalized_field_name=rule_key,
                    mapped_rule_key=rule_key,
                    mapped_label=label,
                    form_type=form_type,
                    source_document_type=DocumentType.PLAN_WORKSHEET,
                    priority=FieldPriority.HIGH,
                    value=selected_value,
                    proposed_value=selected_value,
                    confidence=1,
                    status=ExtractedFieldStatus.EDITED,
                    status_reason=reason,
                )
            )
        if missing_fields:
            created_fields = await repo.add_fields(missing_fields)
            fields.extend(created_fields)
            field_by_rule.update({str(field.mapped_rule_key or ""): field for field in created_fields})

        for rule_key, selected_value in (
            ("form_5500_part_i_6_plan_year_beginning_date", selected_begin),
            ("form_5500_part_i_7_plan_year_ending_date", selected_end),
            ("schedule_a_part_iv_4d_plan_year_beginning_date", selected_begin),
            ("schedule_a_part_iv_4e_plan_year_ending_date", selected_end),
        ):
            field = field_by_rule.get(rule_key)
            if not field or not field.id:
                continue
            updated = await repo.update_field(
                filing_id,
                field.id,
                selected_value,
                status=ExtractedFieldStatus.EDITED,
                status_reason=reason,
            )
            if updated:
                fields = [updated if item.id == updated.id else item for item in fields]

        review.plan_year_resolution = selected_resolution
        review.plan_year_resolution_begin = selected_begin
        review.plan_year_resolution_end = selected_end
        review = await repo.upsert_ftwilliams_review(review)
        published_rules = await FieldRuleService(repo).published_rules()
        resolved_review = await self.prepare_review(
            filing_id,
            send_queries=False,
            apply_automatic_derivations=False,
            preloaded=(filing, fields, published_rules, review),
        )
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_PLAN_YEAR_RESOLVED",
                message="Reviewer resolved the Form 5500 and Schedule A plan year conflict.",
                details={
                    "resolution": selected_resolution.value,
                    "plan_year_begin": selected_begin,
                    "plan_year_end": selected_end,
                },
            )
        )
        await SharedWorksheetDecisions(repo).publish(shared_year_snapshot)
        return resolved_review

    async def select_schedule_a_match(self, filing_id: str, payload: FTWilliamsScheduleAMatchRequest) -> FTWilliamsReview:
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        published_rules = await FieldRuleService(repo).published_rules()
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        if not payload.create_new and not str(payload.ftw_seq_no or "").strip():
            raise ValueError("FTWSeqNo is required unless creating a new Schedule A.")
        fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
        automatic_field_state = self._automatic_field_state(fields)
        review = await repo.get_ftwilliams_review(filing_id)
        if not review:
            review = await self.prepare_review(filing_id, send_queries=False)

        query_identity = self._current_query_identity_from_review(review)
        update_identity = self._identity_from_review(review)
        configured = bool(self.ftwilliams.status()["configured"])
        form_5500_current = self._review_current_values(review, FormType.FORM_5500)
        schedule_a_current: dict[str, str] = {}
        schedule_a_candidates = list(review.schedule_a_candidates or [])
        schedule_a_records = list(review.schedule_a_records or [])
        query_request_xml = review.query_request_xml
        query_response_xml = review.query_response_xml
        error_message = review.error_message
        current_query_success = review.current_query_success
        current_query_complete = review.current_query_complete
        schedule_a_broker_rows = self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows if filing.schedule_a_zero_payment_source
            else filing.schedule_a_broker_rows or review.schedule_a_broker_rows)
        schedule_a_worksheet_summaries = self._normalized_schedule_a_worksheet_summaries(filing.schedule_a_worksheet_summaries or review.schedule_a_worksheet_summaries)

        if not payload.create_new and configured and self._has_current_query_inputs(query_identity):
            response = await self.ftwilliams.run_query(
                FTWilliamsQueryRequest(operation="query_schedule_a", send=True, ftw_seq_no=payload.ftw_seq_no, **query_identity)
            )
            query_request_xml = "\n\n".join(filter(None, [query_request_xml, response.request_xml]))
            if response.raw_response:
                query_response_xml = "\n\n".join(filter(None, [query_response_xml, response.raw_response]))
            success_status = next((status for status in response.statuses if str(status.error_code or "") == "0"), None)
            if response.success and success_status and success_status.query_results:
                if not success_status.ftw_seq_no:
                    success_status.ftw_seq_no = payload.ftw_seq_no
                selected_status = success_status
                schedule_a_current = selected_status.query_results
                update_identity = update_identity | self._identity_from_status(selected_status)
                error_message = None
                current_query_success = True
                schedule_a_candidates = self._merge_schedule_candidate_payloads(schedule_a_candidates, selected_status, fields)
                schedule_a_records = self._merge_schedule_record_payloads(schedule_a_records, selected_status)
            else:
                error_message = response.error or self._status_error(response.statuses) or "Selected FT Williams Schedule A could not be queried."

        new_schedule_desc = None
        if payload.create_new:
            duplicate_record = self._matching_existing_schedule_a_for_create(fields, schedule_a_records)
            if duplicate_record:
                sequence = str(duplicate_record.get("ftw_seq_no") or "").strip() or "unknown"
                raise ValueError(
                    "The uploaded Schedule A already matches existing FT Williams Schedule A "
                    f"sequence {sequence}. Select that record instead of creating a duplicate."
                )
            schedule_a_current = {}
            new_schedule_desc = self._schedule_desc_from_payload_or_fields(payload, fields, schedule_a_records)
            schedule_a_match = {
                "ftw_seq_no": None,
                "score": None,
                "carrier": payload.carrier or self._field_value_by_rule(fields, "schedule_a_part_i_1a_name_of_insurance_company"),
                "carrier_ein": payload.carrier_ein or self._field_value_by_rule(fields, "schedule_a_part_i_1b_insurance_carrier_ein"),
                "contract": payload.contract or self._field_value_by_rule(fields, "schedule_a_part_i_1d_contract_policy_number"),
                "schedule_desc": new_schedule_desc,
                "create_new": True,
                "source": "NEW_SCHEDULE_A",
                "new_target_confirmed": payload.confirm_new_target,
            }
            error_message = None if current_query_success else error_message
            # A new Schedule A has no row to query yet.  The query is still
            # complete when it returned the parent Form 5500 (when present in
            # the package) and the current Schedule A set used to check for a
            # duplicate.  Keeping the previous ``False`` here incorrectly
            # routes a confirmed new record to manual review.
            expects_form_5500 = any(field.form_type == FormType.FORM_5500 for field in fields)
            expects_schedule_a = any(field.form_type == FormType.SCHEDULE_A for field in fields)
            current_query_complete = bool(
                current_query_success
                and (not expects_form_5500 or form_5500_current)
                and (not expects_schedule_a or schedule_a_records)
            )
        else:
            schedule_a_match = {
                "ftw_seq_no": payload.ftw_seq_no,
                "score": None,
                "carrier": payload.carrier or schedule_a_current.get("InsCarrierName") or schedule_a_current.get("INS_CARRIER_NAME"),
                "carrier_ein": payload.carrier_ein or schedule_a_current.get("InsCarrierEIN") or schedule_a_current.get("INS_CARRIER_EIN"),
                "contract": payload.contract or schedule_a_current.get("InsContractNum") or schedule_a_current.get("INS_CONTRACT_NUM"),
                "schedule_desc": schedule_a_current.get("ScheduleDesc") or schedule_a_current.get("SCHEDULE_DESC") or payload.schedule_desc,
                "source": "MANUAL",
            }
        previous_broker_matches = (
            review.schedule_a_broker_matches
            if self._same_schedule_a_selection(review.schedule_a_match, schedule_a_match)
            else []
        )
        fields = self._fields_with_schedule_a_summary_override(
            fields,
            schedule_a_worksheet_summaries,
            new_schedule_desc if payload.create_new else schedule_a_match.get("schedule_desc"),
        )
        fields = self._fields_with_plan_worksheet_identity(fields, schedule_a_worksheet_summaries)
        schedule_a_broker_rows = self._broker_rows_for_schedule_desc(
            schedule_a_broker_rows,
            new_schedule_desc if payload.create_new else schedule_a_match.get("schedule_desc"),
            self._field_value_by_rule(fields, "schedule_a_part_i_1d_contract_policy_number"),
        )
        schedule_a_broker_rows = self._apply_legacy_broker_field_edits(schedule_a_broker_rows, fields)
        broker_roster = bind_roster_review(schedule_a_broker_rows, filing.schedule_a_broker_roster, schedule_a_records,
            self._broker_review_binding_identity(update_identity | {"ftw_seq_no": payload.ftw_seq_no},
                payload.create_new, new_schedule_desc, fields),
            self._can_replace_broker_roster(schedule_a_broker_rows, schedule_a_records, payload.ftw_seq_no, filing.schedule_a_broker_roster),
            source_context=self.source_context_sha256(filing))
        broker_matches, resolved_broker_rows = self._resolve_schedule_a_brokers(
            schedule_a_broker_rows, schedule_a_records, payload.ftw_seq_no, previous_broker_matches,
            create_new=payload.create_new, broker_roster=broker_roster)
        if not schedule_a_broker_rows and filing.schedule_a_broker_roster is None:
            broker_roster = None
        if filing.schedule_a_zero_payment_source:
            from app.services.schedule_a_sunlife_source import zero_payment_destination_review
            broker_roster=await zero_payment_destination_review(filing,fields,schedule_a_records,payload.ftw_seq_no,
                create_new=payload.create_new,current_complete=current_query_complete,fallback=broker_roster)
        broker_match_complete = broker_roster is None or (broker_roster.mode == 'REPLACE' or broker_roster.write_strategy == 'MERGE')
        broker_match_blocked = not broker_match_complete
        if broker_match_blocked:
            error_message = "; ".join(filter(None, [
                error_message,
                "Schedule A broker rows need confirmation before FT Williams can be updated.",
            ]))
        from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
        fields = await SharedWorksheetDecisions(repo).apply(filing,fields,self._identity_from_review(review),
            form_5500_current,schedule_a_current,current_complete=review.current_query_complete is True)
        plan_year_conflict = self._plan_year_conflict(fields, form_5500_current, schedule_a_current)
        plan_year_resolution = self._effective_plan_year_resolution(review, fields, form_5500_current, schedule_a_current)
        plan_year_resolution = plan_year_resolution or next((f.shared_year_resolution for f in fields if f.shared_year_resolution),None)
        plan_year_update_confirmed = plan_year_resolution is not None
        form_5500_block_reason = None if plan_year_update_confirmed else self._form_5500_update_block_reason(fields, form_5500_current)
        schedule_a_block_reason = None if plan_year_update_confirmed else self._schedule_a_update_block_reason(fields, schedule_a_current)
        if form_5500_block_reason:
            error_message = "; ".join(filter(None, [error_message, form_5500_block_reason]))
        if schedule_a_block_reason:
            error_message = "; ".join(filter(None, [error_message, schedule_a_block_reason]))
        fields = [field.model_copy(deep=True) for field in fields]
        candidate_form_5500_fields = self._safe_update_fields(fields, FormType.FORM_5500, form_5500_current)
        safe_form_5500_fields = [] if form_5500_block_reason else candidate_form_5500_fields
        computed_contract_classification = apply_schedule_a_classification(
            fields,
            filing.schedule_a_classification_signals,
        )
        await self._persist_automatic_field_changes(repo, filing_id, automatic_field_state, fields)
        extracted_contract_classification = self._effective_schedule_a_classification(filing, computed_contract_classification)
        ftw_contract_classification = classify_schedule_a_current(schedule_a_current) if schedule_a_current else None
        contract_type_mismatch = bool(
            ftw_contract_classification
            and extracted_contract_classification.contract_type != ftw_contract_classification.contract_type
            and extracted_contract_classification.contract_type.value != "UNKNOWN"
            and ftw_contract_classification.contract_type.value != "UNKNOWN"
        )
        safe_schedule_a_fields = filter_schedule_a_fields_for_contract_type(
            self._safe_update_fields(
                fields,
                FormType.SCHEDULE_A,
                schedule_a_current,
                has_structured_schedule_a_brokers=bool(schedule_a_broker_rows) or filing.schedule_a_broker_roster is not None,
            ),
            extracted_contract_classification.contract_type,
            rules=published_rules,
        )
        comparison_fields = self._comparison_fields(
            fields,
            form_5500_current,
            schedule_a_current,
            update_fields=[*candidate_form_5500_fields, *safe_schedule_a_fields],
            schedule_a_contract_type=extracted_contract_classification.contract_type,
            worksheet_summaries=schedule_a_worksheet_summaries,
        )
        self._mark_plan_worksheet_conflicts(comparison_fields, fields, schedule_a_worksheet_summaries,
            verified_source_sha256=self._complete_roster_source_sha256(schedule_a_broker_rows,filing.schedule_a_broker_roster))
        self._mark_structured_broker_comparisons(comparison_fields, schedule_a_broker_rows, roster=filing.schedule_a_broker_roster)
        include_5500_update = self._should_build_update_payload(review.current_query_sent, form_5500_current)
        include_schedule_a_update = self._should_build_update_payload(review.current_query_sent, schedule_a_current) or (
            payload.create_new and review.current_query_sent
        )
        payload_validation_issues: list[FTWFieldValidationIssue] = []
        try:
            update_xml_5500 = build_single_document_update_xml(
                "DOL5500Data",
                safe_form_5500_fields if include_5500_update else [],
                FormType.FORM_5500,
                transaction_type="1",
                current_values=form_5500_current,
                **update_identity,
            )
        except FTWPayloadValidationError as exc:
            payload_validation_issues.extend(exc.issues)
            update_xml_5500 = ""
        try:
            update_xml_schedule_a = self._build_schedule_a_update_xml(
                safe_schedule_a_fields if include_schedule_a_update else [],
                schedule_a_records,
                payload.ftw_seq_no,
                update_identity,
                all_record_fields=(
                    self._schedule_a_plan_year_fields(safe_schedule_a_fields)
                    if plan_year_update_confirmed
                    else []
                ),
                schedule_update_blocked=bool(schedule_a_block_reason) or broker_match_blocked,
                add_new_schedule_a=payload.create_new,
                new_schedule_desc=new_schedule_desc,
                schedule_a_broker_rows=resolved_broker_rows,
                form_5500_current_values=form_5500_current,
                replace_broker_roster=broker_roster is not None and broker_roster.mode == 'REPLACE',
                merge_broker_roster=broker_roster is not None and broker_roster.write_strategy == 'MERGE',
            )
        except FTWPayloadValidationError as exc:
            payload_validation_issues.extend(exc.issues)
            update_xml_schedule_a = ""
        if payload_validation_issues:
            validation_message = str(FTWPayloadValidationError(payload_validation_issues))
            error_message = "; ".join(filter(None, [error_message, validation_message]))
        proposed_xml = combine_ftw_update_xml(update_xml_5500, update_xml_schedule_a)
        await repo.update_filing(filing_id, {"proposed_xml": proposed_xml})

        updated_review = FTWilliamsReview(
            **{
                **review.model_dump(exclude={"id", "created_at", "updated_at"}),
                "status": FTWilliamsReviewStatus.CURRENT_QUERIED if current_query_success else FTWilliamsReviewStatus.PREVIEW_READY,
                "current_query_success": current_query_success,
                "current_query_complete": current_query_complete,
                "query_access_verified": bool(current_query_success and current_query_complete),
                "plan_year_conflict": plan_year_conflict,
                "plan_year_resolution": plan_year_resolution,
                "plan_year_resolution_begin": review.plan_year_resolution_begin if plan_year_resolution else None,
                "plan_year_resolution_end": review.plan_year_resolution_end if plan_year_resolution else None,
                "schedule_a_match": schedule_a_match,
                "schedule_a_candidates": schedule_a_candidates,
                "schedule_a_records": schedule_a_records,
                "schedule_a_broker_rows": schedule_a_broker_rows,
                "schedule_a_broker_roster": broker_roster,
                "schedule_a_broker_matches": broker_matches,
                "schedule_a_broker_match_complete": broker_match_complete,
                "schedule_a_worksheet_summaries": schedule_a_worksheet_summaries,
                "schedule_a_contract_type": extracted_contract_classification.contract_type,
                "schedule_a_contract_type_reason": extracted_contract_classification.reason,
                "schedule_a_contract_type_confirmed": True,
                "schedule_a_contract_type_confidence": extracted_contract_classification.confidence,
                "schedule_a_contract_type_evidence": list(extracted_contract_classification.evidence),
                "ftw_schedule_a_contract_type": ftw_contract_classification.contract_type if ftw_contract_classification else review.ftw_schedule_a_contract_type,
                "ftw_schedule_a_contract_type_reason": ftw_contract_classification.reason if ftw_contract_classification else review.ftw_schedule_a_contract_type_reason,
                "schedule_a_contract_type_mismatch": contract_type_mismatch,
                "query_request_xml": query_request_xml,
                "query_response_xml": query_response_xml,
                "form_5500_current_values": form_5500_current,
                "schedule_a_current_values": schedule_a_current,
                "update_xml_5500": update_xml_5500,
                "update_xml_schedule_a": update_xml_schedule_a,
                "error_message": error_message,
                "client_error": self._normalize_review_error(error_message, comparison_fields),
                "fields": comparison_fields,
                **update_identity,
                "ftw_seq_no": payload.ftw_seq_no,
            }
        )
        self._mark_broker_review_destination(updated_review, fields)
        decision_counts = self._review_decision_count_updates(updated_review)
        updated_review = updated_review.model_copy(update=decision_counts)
        updated_review.id = review.id
        updated_review.created_at = review.created_at
        updated_review = await repo.upsert_ftwilliams_review(updated_review)
        filing_updates = {
            "schedule_a_contract_type": extracted_contract_classification.contract_type,
            "schedule_a_contract_type_reason": extracted_contract_classification.reason,
            "schedule_a_contract_type_confirmed": True,
            "schedule_a_contract_type_confidence": extracted_contract_classification.confidence,
            "schedule_a_contract_type_evidence": list(extracted_contract_classification.evidence),
        }
        classification_relevant_fields = filter_schedule_a_fields_for_contract_type(
            fields,
            extracted_contract_classification.contract_type,
            rules=published_rules,
        )
        filing_updates |= self._review_field_count_updates(fields, classification_relevant_fields)
        filing_updates |= decision_counts
        if ftw_contract_classification:
            filing_updates |= {
                "ftw_schedule_a_contract_type": ftw_contract_classification.contract_type,
                "ftw_schedule_a_contract_type_reason": ftw_contract_classification.reason,
            }
        await repo.update_filing(filing_id, filing_updates)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_SCHEDULE_A_MATCH_SELECTED",
                message="Reviewer selected the FT Williams Schedule A sequence." if not payload.create_new else "Reviewer marked the uploaded Schedule A as a new FT Williams Schedule A.",
                details=schedule_a_match,
            )
        )
        return updated_review

    async def set_schedule_a_broker_matches(
        self,
        filing_id: str,
        payload: FTWilliamsBrokerMatchesRequest,
    ) -> FTWilliamsReview:
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        review = await repo.get_ftwilliams_review(filing_id)
        if not review:
            review = await self.prepare_review(filing_id, send_queries=False)

        seen_extracted: set[int] = set()
        seen_ftw: set[int] = set()
        decisions: list[ScheduleABrokerMatch] = []
        for decision in payload.decisions:
            if decision.extracted_index in seen_extracted:
                raise ValueError(f"Extracted broker row {decision.extracted_index + 1} was submitted more than once.")
            seen_extracted.add(decision.extracted_index)
            if decision.create_new:
                decisions.append(
                    ScheduleABrokerMatch(
                        extracted_index=decision.extracted_index,
                        status="CONFIRMED_NEW",
                        resolved=True,
                        reason="Reviewer confirmed this is a new FT Williams broker row.",
                    )
                )
                continue
            if decision.ftw_index is None:
                raise ValueError("Each broker decision must select an FT Williams row or add a new row.")
            if decision.ftw_index in seen_ftw:
                raise ValueError(f"FT Williams broker row {decision.ftw_index + 1} was assigned more than once.")
            seen_ftw.add(decision.ftw_index)
            decisions.append(
                ScheduleABrokerMatch(
                    extracted_index=decision.extracted_index,
                    ftw_index=decision.ftw_index,
                    status="CONFIRMED",
                    resolved=True,
                    reason="Reviewer confirmed the FT Williams broker row.",
                )
            )

        selected_record = next((record for record in review.schedule_a_records
            if str(record.get("ftw_seq_no") or "") == str(review.ftw_seq_no or "")), None)
        # Validate the complete decision set against this Schedule A snapshot
        # before saving anything. Never persist an out-of-range/stale target.
        match_schedule_a_brokers(
            self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows),
            current_schedule_a_broker_rows(selected_record),
            decisions={decision.extracted_index: {
                "ftw_index": decision.ftw_index,
                "create_new": decision.status == "CONFIRMED_NEW",
            } for decision in decisions},
        )
        review.schedule_a_broker_matches = decisions
        await repo.upsert_ftwilliams_review(review)
        updated_review = await self.prepare_review(filing_id, send_queries=False)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_SCHEDULE_A_BROKERS_MATCHED",
                message="Schedule A broker row decisions saved.",
                details={"decision_count": len(decisions)},
            )
        )
        return updated_review

    async def update_schedule_a_broker_rows(
        self,
        filing_id: str,
        payload: FTWilliamsScheduleABrokerRowsRequest,
        *, actor: str = "",
    ) -> FTWilliamsReview:
        """Replace reviewer-visible broker rows after validating the exact FTW payload."""
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")

        if payload.action == 'reviewed':
            return await self._confirm_schedule_a_broker_review(filing_id, payload, actor=actor)
        if payload.action == 'identity_reviewed':
            return await self._save_broker_identity_review(filing_id, payload, actor=actor)

        rows = self._normalized_schedule_a_broker_rows(payload.rows)
        # Address acknowledgements are server-issued during source-bound review.
        from app.services.broker_address_policy import ADDRESS_CONFIRMATION, apply_address_policy
        for row in rows:
            row.validation_results = [v for v in row.validation_results if v.validator != ADDRESS_CONFIRMATION]
        rows = apply_address_policy(rows)
        try:
            # Let reviewers correct one broker at a time even when another row
            # is still invalid. The complete set is validated again before send.
            if payload.edited_index is not None:
                if payload.edited_index < 0 or payload.edited_index >= len(rows):
                    raise ValueError("The edited broker row no longer exists. Refresh and try again.")
                validation_rows: list[ScheduleABrokerRow | None] = [None] * payload.edited_index
                validation_rows.append(rows[payload.edited_index])
                schedule_a_broker_update_values(validation_rows, require_complete=False)
            elif payload.action != "excluded":
                schedule_a_broker_update_values(rows, require_complete=False)
        except FTWPayloadValidationError as exc:
            raise ValueError(self._friendly_broker_validation_error(exc)) from exc

        zip_confirmed = False
        if payload.action == "edited" and payload.edited_index is not None and filing.schedule_a_broker_rows:
            # An indexed edit is one row, not permission to replace other rows
            # or discard the source holds/evidence sent by an older client.
            if len(rows) != len(filing.schedule_a_broker_rows):
                raise ValueError("Broker rows changed. Refresh before editing a row.")
            index = payload.edited_index
            previous = filing.schedule_a_broker_rows[index]
            row = rows[index]
            row.payment_components=deepcopy(previous.payment_components)
            row.printed_commission_total=previous.printed_commission_total
            row.printed_fee_total=previous.printed_fee_total
            row.payment_rule_version=previous.payment_rule_version
            rows = [row if i == index else saved.model_copy(deep=True)
                    for i, saved in enumerate(filing.schedule_a_broker_rows)]
            row.evidence = deepcopy(previous.evidence)
            row.confidence = previous.confidence
            if any(getattr(previous, attr) != getattr(row, attr) for attr in BROKER_IDENTITY_ATTRIBUTES):
                row.validation_results = [v for v in row.validation_results if v.validator != "reviewer_broker_identity_confirmation"]
                row.validation_results.append(ExtractionValidationResult(
                    validator="reviewer_broker_identity_confirmation", status="PASS",
                    normalized_value=broker_identity_review_key(row),
                    reason="Reviewer explicitly edited this recipient identity; original source evidence is retained."))
            for result in previous.validation_results:
                if result.status == "ERROR" and result.validator in SOURCE_REVIEW_VALIDATORS:
                    if result not in row.validation_results:
                        row.validation_results.append(result.model_copy(deep=True))
            zip_errors = [result for result in row.validation_results
                          if result.validator == "source_zip_shape" and result.status == "ERROR"]
            # Only an explicit row save with a complete ZIP can acknowledge this
            # specific source warning. Never infer missing digits on ingestion.
            zip_confirmed = bool(zip_errors and re.fullmatch(r"\d{5}(?:-?\d{4})?", (row.zip_code or "").strip()))
            if zip_confirmed:
                for result in zip_errors:
                    result.status = "WARN"
                    result.reason += " Resolved by explicit reviewer ZIP confirmation."
                    result.normalized_value = row.zip_code
                row.validation_results = [v for v in row.validation_results if v.validator != "reviewer_zip_confirmation"]
                row.validation_results.append(ExtractionValidationResult(
                    validator="reviewer_zip_confirmation", status="PASS",
                    reason="Reviewer confirmed the ZIP; original printed source evidence is retained.",
                    normalized_value=row.zip_code,
                ))
            if any(result.status == "ERROR" for result in row.validation_results):
                row.decision = "REVIEW_REQUIRED"
            elif previous.decision == "REVIEW_REQUIRED":
                # A manual correction is not successful automatic extraction.
                row.decision = "UNASSESSED" if zip_confirmed else "REVIEW_REQUIRED"

        for row in rows:
            row.validation_results = [v for v in row.validation_results if v.validator != "complete_source_broker_roster"]
        invalidated_roster = source_roster_review(rows, getattr(filing, "schedule_a_broker_roster", None))
        invalidated_roster.reviewer_confirmation = None
        invalidated_roster = source_roster_review(rows, invalidated_roster)
        invalidated_roster.reasons.insert(0, "Broker edits invalidate source-list verification. Reprocess or review the complete source before replacement.")
        await repo.update_filing(filing_id, {"schedule_a_broker_rows": rows,
            "schedule_a_broker_roster": invalidated_roster.model_dump(mode="json"), "error_message": None})
        review = await repo.get_ftwilliams_review(filing_id)
        if review:
            # Row indexes may change after an edit or exclusion. Re-resolve them
            # instead of carrying a decision to the wrong FT Williams row.
            review.schedule_a_broker_matches = []
            await repo.upsert_ftwilliams_review(review)
        updated_review = await self.prepare_review(filing_id, send_queries=False)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_SCHEDULE_A_BROKER_ROWS_UPDATED",
                message="Reviewer edited the Schedule A broker rows used for the FT Williams update.",
                details={"broker_row_count": len(rows), "edited_index": payload.edited_index,
                         "reviewer_zip_confirmed": zip_confirmed},
            )
        )
        return updated_review

    async def _confirm_schedule_a_broker_review(self, filing_id, payload, *, actor):
        from app.services.broker_review_confirmation import confirm_broker_review
        from app.services.schedule_a_extraction_pipeline import _source_text_supports_value, parse_decimal
        if not payload.review or not actor:
            raise ValueError('Authenticated reviewer and complete broker review are required.')
        filing,current,status=await self._broker_review_confirmation_context(filing_id)
        repo = get_repository()
        source_fields = {field.mapped_rule_key: field for field in await repo.list_fields(filing_id)}
        source_totals = tuple(
            parse_decimal(field.value) if field and field.page and _source_text_supports_value(field.value, field.source_text or '') else None
            for field in (source_fields.get(key) for key in (
                'schedule_a_part_i_3b_amount_of_commissions', 'schedule_a_part_i_3c_amount_of_fees'))
        )
        try:
            rows, confirmed = confirm_broker_review(payload.rows, self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows), status, payload.review,
                actor=actor, source_context=self.source_context_sha256(filing), snapshot=status.current_snapshot_sha256,
                expected_payment_totals=source_totals)
        except FTWPayloadValidationError as exc:
            raise ValueError(self._friendly_broker_validation_error(exc)) from exc
        confirmed = source_roster_review(rows, confirmed)
        if not self._can_replace_broker_roster(rows, current.schedule_a_records, current.ftw_seq_no, confirmed):
            raise ValueError('Current FTWilliam broker fields cannot safely be replaced. Review the source and destination.')
        saved = await repo.save_broker_review(filing_id, filing.updated_at, {
            'schedule_a_broker_rows': rows, 'schedule_a_broker_roster': confirmed,
            'error_message': None})
        if not saved:
            raise ValueError('Filing changed while saving the broker review. Refresh and review again.')
        await repo.add_audit(AuditLog(filing_id=filing_id, event='SCHEDULE_A_BROKER_REVIEW_CONFIRMED',
            message='Reviewer confirmed the complete broker list and classified payments.',
            details=confirmed.reviewer_confirmation))
        current.schedule_a_broker_matches = []
        await repo.upsert_ftwilliams_review(current)
        return await self.prepare_review(filing_id, send_queries=False)

    async def _save_broker_identity_review(self,filing_id,payload,*,actor):
        from app.services.broker_identity_review import save_identity_choice
        if not payload.identity_review or not actor:
            raise ValueError('Authenticated reviewer and recipient identity confirmation are required.')
        filing,current,status=await self._broker_review_confirmation_context(filing_id)
        rows=self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows)
        updated=save_identity_choice(rows,status,payload.identity_review,actor=actor,
            source_context=self.source_context_sha256(filing),snapshot=status.current_snapshot_sha256)
        repo=get_repository()
        saved=await repo.save_broker_review(filing_id,filing.updated_at,{'schedule_a_broker_roster':updated,'error_message':None})
        if not saved:raise ValueError('Filing changed while saving identity confirmation. Refresh and review again.')
        proof=next(p for p in updated.identity_reviews if p['group_id']==payload.identity_review.group_id)
        await repo.add_audit(AuditLog(filing_id=filing_id,event='SCHEDULE_A_BROKER_IDENTITY_CONFIRMED',
            message='Reviewer saved a source-bound recipient grouping decision. No FTWilliam update was sent.',details=proof))
        return await self.prepare_review(filing_id,send_queries=False)

    async def _broker_review_confirmation_context(self,filing_id):
        repo = get_repository()
        # Query through the existing read-only vendor path before accepting a review.
        current = await self.prepare_review(filing_id, send_queries=True)
        error = self._broker_review_destination_error(current, await repo.list_fields(filing_id))
        if error:
            raise ValueError(error)
        filing = await repo.get_filing(filing_id)
        status = current.schedule_a_broker_roster
        if not status:
            raise ValueError('Broker source evidence is unavailable. Reprocess the source first.')
        # Validate the current stored PDF, not just its filename or storage key.
        from app.services.storage import StorageService
        documents = [d for d in filing.package_documents if str(d.get('document_type')) == 'SCHEDULE_A']
        if not documents:
            documents = [{'s3_key': filing.s3_key, 's3_bucket': filing.s3_bucket,
                'storage_path': filing.storage_path, 'source_sha256': status.source_sha256}]
        if len(documents) != 1:
            raise ValueError('A single source Schedule A PDF is required for this broker review.')
        document = documents[0]
        expected_source = document.get('source_sha256') or status.source_sha256
        if not expected_source:
            raise ValueError('The source PDF hash is unavailable. Reprocess the PDF before confirming brokers.')
        source_bytes = await asyncio.to_thread(StorageService().load_pdf, document['s3_key'],
            bucket=document.get('s3_bucket'), local_path=document.get('storage_path'))
        if hashlib.sha256(source_bytes).hexdigest() != expected_source:
            raise ValueError('Source PDF changed. Reprocess and review the current PDF.')
        return filing,current,status

    def _broker_review_binding_identity(self, identity, create_new, description, fields):
        if not create_new:
            return identity
        return {**identity, 'ftw_seq_no': None, 'new_schedule_a': {
            'schedule_desc': description,
            'contract': self._field_value_by_rule(fields, 'schedule_a_part_i_1d_contract_policy_number'),
            'carrier_ein': self._field_value_by_rule(fields, 'schedule_a_part_i_1b_insurance_carrier_ein'),
        }}

    @staticmethod
    def _possible_padded_contract_matches(selected, records):
        """Related zero/suffix forms are target hints, never permission to trim an ID."""
        source=str(selected.get('contract') or '').strip()
        suffix_list=re.fullmatch(r'([A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)(?:[ \t]+\d{1,4})+',source)
        listed_base=FTWilliamsReviewService._contract_text(suffix_list[1]).lstrip('0') if suffix_list else None
        contract = FTWilliamsReviewService._contract_text(selected.get('contract')).lstrip('0')
        contract_core = contract.rstrip('0')
        ein = re.sub(r'\D', '', str(selected.get('carrier_ein') or ''))
        if not re.search(r'[0-9]', contract_core) or not ein:
            return []
        possible_matches = []
        for record in records:
            values = record.get("query_results") or {}
            record_ein = re.sub(r"\D", "", str(values.get("InsCarrierEIN") or ""))
            other = FTWilliamsReviewService._contract_text(values.get("InsContractNum")).lstrip("0")
            if record_ein == ein and other != contract and (other.rstrip("0") == contract_core or other==listed_base):
                possible_matches.append(record)
        return possible_matches

    def _discard_unsubmitted_auto_new_target_after_source_change(
        self, review: FTWilliamsReview | None, fields: list[ExtractedField],
    ) -> FTWilliamsReview | None:
        match = review.schedule_a_match if review else None
        if (
            not match
            or not match.get("create_new")
            or match.get("source") != "AUTO_NEW_SCHEDULE_A"
            or match.get("new_target_confirmed")
            or review.update_attempted_count
            or review.update_response_xml
            or review.active_failure
            or review.status in {
                FTWilliamsReviewStatus.UPDATE_SENT,
                FTWilliamsReviewStatus.UPDATE_FAILED,
                FTWilliamsReviewStatus.UPDATE_UNKNOWN,
            }
        ):
            return review
        contract = self._field_value_by_rule(fields, "schedule_a_part_i_1d_contract_policy_number")
        ein = self._field_value_by_rule(fields, "schedule_a_part_i_1b_insurance_carrier_ein")
        if (
            self._normalize_contract(contract) != self._normalize_contract(match.get("contract"))
            or self._normalize_ein_digits(ein) != self._normalize_ein_digits(match.get("carrier_ein"))
        ):
            return review.model_copy(update={"schedule_a_match": None})
        return review

    @staticmethod
    def _padded_contract_review_error(selected, records):
        possible = FTWilliamsReviewService._possible_padded_contract_matches(selected, records)
        if possible and selected.get('new_target_confirmed') is not True:
            sequences = ', '.join(str(r.get('ftw_seq_no')) for r in possible)
            return f'The policy number may refer to existing Schedule A #{sequences}. Select it or explicitly confirm a separate new Schedule A.'
        return None

    def _new_broker_destination_error(self, review, fields=None):
        selected = review.schedule_a_match or {}
        if not selected.get('create_new'):
            return None
        if (review.current_query_complete is not True or not review.current_year_exists
                or review.bring_forward_required or review.ftw_editable is not True
                or not all((review.ftw_customer_id, review.ftw_plan_id, review.year))):
            return 'Refresh the current editable FTWilliam plan and complete Schedule A list before approving new-record brokers.'
        description = str(selected.get('schedule_desc') or '').strip()
        contract = self._normalize_contract(selected.get('contract'))
        ein = self._normalize_ein_digits(selected.get('carrier_ein'))
        if not description or not contract or len(ein) != 9 or review.ftw_seq_no:
            return 'Confirm the new Schedule A description, carrier EIN and policy number before approving brokers.'
        candidate_seqs = {str(c.get('ftw_seq_no')) for c in review.schedule_a_candidates if c.get('ftw_seq_no')}
        record_seqs = {str(r.get('ftw_seq_no')) for r in review.schedule_a_records if r.get('ftw_seq_no') and r.get('query_results')}
        if candidate_seqs - record_seqs:
            return 'Refresh every existing Schedule A before approving brokers for a new record.'
        for record in review.schedule_a_records:
            current = record.get('query_results') or {}
            if normalize_compare_value(current.get('ScheduleDesc')) == normalize_compare_value(description):
                return 'This new Schedule A description already exists. Refresh and select the existing record.'
            if (self._normalize_ein_digits(current.get('InsCarrierEIN')) == ein
                    and self._normalize_contract(current.get('InsContractNum')) == contract):
                return 'This policy already exists in FTWilliam. Select the existing Schedule A instead of creating a duplicate.'
        possible_error = self._padded_contract_review_error(selected, review.schedule_a_records)
        if possible_error:
            return possible_error
        if fields is not None:
            actual_contract = self._field_value_by_rule(fields, 'schedule_a_part_i_1d_contract_policy_number')
            actual_ein = self._field_value_by_rule(fields, 'schedule_a_part_i_1b_insurance_carrier_ein')
            if self._normalize_contract(actual_contract) != contract or self._normalize_ein_digits(actual_ein) != ein:
                return 'The source policy identity changed. Review the new Schedule A destination again.'
        return None

    def _broker_review_destination_error(self, review, fields=None):
        if not review.current_query_success or review.current_query_complete is False or review.ftw_editable is False:
            return 'Refresh the current editable FTWilliam plan before approving brokers.'
        if (review.current_query_success and not review.ftw_seq_no and review.schedule_a_records
                and not (review.schedule_a_match or {}).get('create_new') and fields):
            statuses = [FTWilliamsStatusItem(type='ScheduleA', error_code='0', ftw_seq_no=str(record.get('ftw_seq_no') or ''),
                query_results=record.get('query_results') or {}) for record in review.schedule_a_records]
            winners = self._top_schedule_a_matches(fields, statuses)
            if len(winners) > 1:
                return 'Multiple eligible Schedule A records share the highest match score. Select the correct record; a tie is not an automatic match.'
            if not winners:
                return ('The current FT Williams Schedule A list is loaded, but this source policy has no eligible existing match. '
                        'Select a matching destination or confirm a new Schedule A; a different policy number cannot be overwritten automatically.')
        if (review.schedule_a_match or {}).get('create_new'):
            return self._new_broker_destination_error(review, fields)
        if (not review.ftw_seq_no or not review.schedule_a_match
                or not any(str(r.get('ftw_seq_no')) == str(review.ftw_seq_no) for r in review.schedule_a_records)):
            return 'Select and refresh an existing Schedule A, or confirm a new Schedule A, before approving brokers.'
        return None

    def _mark_broker_review_destination(self, review, fields):
        if review.schedule_a_broker_roster:
            from app.services.broker_payment_reconciliation import payment_reconciliation
            review.schedule_a_broker_roster.payment_reconciliation = payment_reconciliation(review.schedule_a_broker_rows, fields)
            reason = self._broker_review_destination_error(review, fields)
            review.schedule_a_broker_roster.destination_ready = reason is None
            review.schedule_a_broker_roster.destination_reason = reason
        self._mark_pending_broker_updates(review)

    def _mark_pending_broker_updates(self, review):
        # Derive from the last actual vendor snapshot, never from a prior
        # receipt or the fact that the user approved the proposed roster.
        review.broker_updates_pending = bool(review.schedule_a_broker_roster
            and ((review.schedule_a_broker_roster.mode != 'REPLACE' and review.schedule_a_broker_roster.write_strategy != 'MERGE')
                 or self._review_has_broker_updates(review)))
        status = review.schedule_a_broker_roster
        confirmation = status.reviewer_confirmation if status else None
        proof = (status.verified_update if status else None) or (confirmation or {}).get('verified_update') or {}
        review.broker_update_verified = bool(status and (status.mode == 'REPLACE' or status.write_strategy == 'MERGE')
            and not review.broker_updates_pending and proof.get('broker_values_verified') is True
            and proof.get('approved_roster_sha256') == status.roster_sha256
            and proof.get('source_context_sha256') == review.source_context_sha256
            and proof.get('source_sha256') == status.source_sha256
            and proof.get('verified_snapshot_sha256') == status.current_snapshot_sha256)
        if (review.broker_update_verified and review.update_receipt
                and review.update_attempted_count == 0):
            review.status = FTWilliamsReviewStatus.UPDATE_SENT

    async def _acknowledge_verified_broker_review(self, filing_id, sent, current, observations, *, broker_updates_selected=True):
        """Keep approval after our verified write, never after an external edit.

        Called only after full verification succeeds. A second fresh snapshot
        must still equal that literal read-back; source, roster and the durable
        original confirmation must not have changed during the write.
        """
        from app.services.broker_review_confirmation import confirmation_matches
        status = sent.schedule_a_broker_roster
        confirmation = status.reviewer_confirmation if status else None
        if (not broker_updates_selected or not status or (status.mode != 'REPLACE' and status.write_strategy != 'MERGE') or not sent.update_xml_schedule_a
                or (status.write_strategy != 'MERGE' and not broker_roster_is_complete(sent.schedule_a_broker_rows, status))
                or not current.current_query_success or current.current_query_complete is False
                or not current.schedule_a_broker_roster):
            return False
        identity = lambda review: {**self._identity_from_review(review), 'ftw_seq_no': str(review.ftw_seq_no or '')}
        created = bool((sent.schedule_a_match or {}).get('create_new') and not sent.ftw_seq_no)
        if created:
            if not self._verified_created_broker_destination(sent, current, observations):
                return False
        elif identity(sent) != identity(current):
            return False
        sequence = str(current.ftw_seq_no if created else sent.ftw_seq_no or '')
        selected = next((r for r in current.schedule_a_records if str(r.get('ftw_seq_no')) == sequence), None)
        observed = [o for o in observations if o.get('form_type') == FormType.SCHEDULE_A.value
            and (not o.get('expected_sequence') if created else str(o.get('expected_sequence')) == sequence)
            and str(o.get('actual_sequence')) == sequence]
        documents = [d for d in self._schedule_update_documents_with_sequences(sent)
            if (not d.get('__ftw_seq_no') if created else str(d.get('__ftw_seq_no')) == sequence)]
        if (not selected or len(observed) != 1 or len(documents) != 1
                or observed[0].get('values') != selected.get('query_results')
                or observed[0].get('broker_rows') != selected.get('query_subparts')
                or self._compare_readback_document(FormType.SCHEDULE_A, documents[0], selected['query_results'],
                    actual_subparts=selected.get('query_subparts', {}))):
            return False
        # A partial send can preserve the old roster even while the review
        # carries an approved replacement. Matching that payload to read-back
        # proves preservation, not that the approved brokers were updated.
        try:
            if status.write_strategy == 'MERGE':
                approved = {key: documents[0][key] for key in ('InsBrokerCommTotAmt', 'InsBrokerFeesTotAmt', '__subparts__')
                            if key in documents[0]}
            else:
                approved = schedule_a_broker_replacement_expectation([
                    row for row in self._normalized_schedule_a_broker_rows(sent.schedule_a_broker_rows)
                    if broker_row_has_payment(row)])
        except (ValueError, FTWPayloadValidationError):
            return False
        if ('Broker' not in (documents[0].get('__subparts__') or {})
                or self._compare_readback_document(FormType.SCHEDULE_A, approved, documents[0],
                    actual_subparts=documents[0].get('__subparts__', {}))
                or self._compare_readback_document(FormType.SCHEDULE_A, approved, selected['query_results'],
                    actual_subparts=selected.get('query_subparts', {}))):
            return False
        repo = get_repository()
        filing = await repo.get_filing(filing_id)
        if not filing or (not filing.schedule_a_broker_roster and status.write_strategy != 'MERGE'):
            return False
        source_context = self.source_context_sha256(filing)
        rows = self._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows)
        rows = self._apply_legacy_broker_field_edits(rows, await repo.list_fields(filing_id))
        from app.services.schedule_a_broker_roster import _fingerprint
        if (source_context != (confirmation.get('source_context_sha256') if confirmation else sent.source_context_sha256)
                or getattr(filing.schedule_a_broker_roster, 'reviewer_confirmation', None) != confirmation
                or _fingerprint(rows) != _fingerprint(sent.schedule_a_broker_rows)
                or (status.write_strategy != 'MERGE' and not broker_roster_is_complete(rows, filing.schedule_a_broker_roster))):
            return False
        if confirmation and (source_context != confirmation.get('source_context_sha256')
                or not confirmation_matches(rows, status)):
            return False
        updated = status.model_copy(deep=True)
        updated.current_snapshot_sha256 = current.schedule_a_broker_roster.current_snapshot_sha256
        if not updated.current_snapshot_sha256:
            return False
        proof = {'at': datetime.utcnow().isoformat(), 'broker_values_verified': True,
            'approved_roster_sha256': _fingerprint(rows), 'source_context_sha256': source_context,
            'source_sha256': status.source_sha256, 'previous_snapshot_sha256': status.current_snapshot_sha256,
            'verified_snapshot_sha256': updated.current_snapshot_sha256, 'destination': identity(current)}
        updated.verified_update = proof
        if confirmation:
            updated.reviewer_confirmation = {**confirmation,
                'snapshot_sha256': updated.current_snapshot_sha256, 'verified_update': proof}
        saved = await repo.save_broker_review(filing_id, filing.updated_at, {'schedule_a_broker_roster': updated})
        if not saved:
            return False
        await repo.add_audit(AuditLog(filing_id=filing_id, event='SCHEDULE_A_BROKER_REVIEW_UPDATE_VERIFIED',
            message='The approved roster was saved and verified on the same Schedule A.', details=proof))
        return True

    def _verified_created_broker_destination(self, sent, current, observations):
        """Advance a new-target approval only to our uniquely verified new record.

        The vendor assigns the sequence. Verify the complete fresh replacement
        set against the saved read-back, including every preserved sibling;
        never infer creation from a new sequence or a carrier-name match alone.
        """
        if (self._identity_from_review(sent) != self._identity_from_review(current)
                or current.current_query_complete is not True or not current.ftw_seq_no
                or (current.schedule_a_match or {}).get('create_new')):
            return False
        sequence = str(current.ftw_seq_no)
        if sequence in {str(r.get('ftw_seq_no')) for r in sent.schedule_a_records}:
            return False
        documents = self._schedule_update_documents_with_sequences(sent)
        new_documents = [d for d in documents if not d.get('__ftw_seq_no')]
        records = {str(r.get('ftw_seq_no')): r for r in current.schedule_a_records if r.get('ftw_seq_no')}
        seen = [o for o in observations if o.get('form_type') == FormType.SCHEDULE_A.value]
        if (len(new_documents) != 1 or len(documents) != len(records)
                or len(records) != len(current.schedule_a_records) or len(seen) != len(records)
                or normalize_compare_value(new_documents[0].get('ScheduleDesc')) !=
                    normalize_compare_value((sent.schedule_a_match or {}).get('schedule_desc'))):
            return False
        for document in documents:
            target = str(document.get('__ftw_seq_no') or sequence)
            record = records.get(target)
            observed = [o for o in seen if str(o.get('actual_sequence')) == target
                and str(o.get('expected_sequence') or '') == str(document.get('__ftw_seq_no') or '')]
            if (not record or len(observed) != 1
                    or observed[0].get('values') != record.get('query_results')
                    or observed[0].get('broker_rows') != record.get('query_subparts')
                    or self._compare_readback_document(FormType.SCHEDULE_A, document,
                        record.get('query_results', {}), actual_subparts=record.get('query_subparts', {}))):
                return False
        return True

    def _friendly_broker_validation_error(
        self,
        error: FTWPayloadValidationError,
    ) -> str:
        if not error.issues:
            return "The broker rows are not valid for FT Williams."
        issue = error.issues[0]
        match = re.fullmatch(
            r"(Name|AddressLine1|AddressLine2|City|State|ZipCode|CommPdAmt|FeesPdAmt|FeesPdText|Code)(\d+|XX)",
            issue.tag,
        )
        field_name = {
            "Name": "Broker / person",
            "AddressLine1": "Address line 1",
            "AddressLine2": "Address line 2",
            "City": "City",
            "State": "State",
            "ZipCode": "ZIP code",
            "CommPdAmt": "Commission",
            "FeesPdAmt": "Fee",
            "FeesPdText": "Purpose",
            "Code": "Organization code",
        }.get(match.group(1) if match else issue.tag, issue.tag)
        row_number = int(match.group(2)) if match and match.group(2).isdigit() else 1
        expected = ftw_expected_format(issue.tag)
        return (
            f"Broker row {row_number} - {field_name}: {issue.reason}. "
            f"Current value: {issue.value or 'blank'}. Expected: {expected}."
        )

    async def set_schedule_a_contract_type(
        self,
        filing_id: str,
        payload: FTWilliamsScheduleAContractTypeRequest,
    ) -> FTWilliamsReview:
        repo = get_repository()
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(repo, filing_id)
        published_rules = await FieldRuleService(repo).published_rules()
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        if payload.contract_type not in {
            ScheduleAContractType.EXPERIENCE_RATED,
            ScheduleAContractType.NONEXPERIENCE_RATED,
            ScheduleAContractType.NEEDS_REVIEW,
        }:
            raise ValueError("Choose experience-rated, nonexperience-rated, or needs review.")

        confirmed = payload.contract_type in {
            ScheduleAContractType.EXPERIENCE_RATED,
            ScheduleAContractType.NONEXPERIENCE_RATED,
        }
        reason = (payload.reason or "").strip() or (
            "Reviewer confirmed Schedule A contract type."
            if confirmed
            else "Reviewer marked Schedule A contract type as needing review."
        )
        await repo.update_filing(
            filing_id,
            {
                "schedule_a_contract_type": payload.contract_type,
                "schedule_a_contract_type_reason": reason,
                "schedule_a_contract_type_confirmed": confirmed,
                "error_message": None,
            },
        )
        fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
        relevant_fields = filter_schedule_a_fields_for_contract_type(fields, payload.contract_type, rules=published_rules)
        await repo.update_filing(
            filing_id,
            self._review_field_count_updates(fields, relevant_fields),
        )
        # Rebuild the complete preview and replace-style XML. Mutating only the
        # comparison flags can leave an opposite contract-type tag in stale XML.
        updated_review = await self.prepare_review(filing_id, send_queries=False)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="SCHEDULE_A_CONTRACT_TYPE_CONFIRMED" if confirmed else "SCHEDULE_A_CONTRACT_TYPE_NEEDS_REVIEW",
                message="Reviewer updated the Schedule A contract classification.",
                details={"contract_type": payload.contract_type, "reason": reason},
            )
        )
        return updated_review

    def _review_field_count_updates(
        self,
        all_fields: list[ExtractedField],
        relevant_fields: list[ExtractedField],
    ) -> dict:
        all_fields = [field for field in all_fields if not is_retired_field(field) and not self._is_schedule_a_broker_flat_field(field)]
        relevant_fields = [field for field in relevant_fields if not is_retired_field(field) and not self._is_schedule_a_broker_flat_field(field)]
        review_fields = [field for field in relevant_fields if field.priority != FieldPriority.IGNORE]
        found_fields = [
            field
            for field in review_fields
            if field.status not in {ExtractedFieldStatus.MISSING, ExtractedFieldStatus.UNMAPPED}
            and str(field.proposed_value or field.value or "").strip()
        ]
        missing_high = len(
            [field for field in review_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.HIGH]
        )
        missing_medium = len(
            [field for field in review_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.MEDIUM]
        )
        missing_low = len(
            [field for field in review_fields if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.LOW]
        )
        low_confidence = len([field for field in review_fields if field.status == ExtractedFieldStatus.LOW_CONFIDENCE])
        unmapped = len([field for field in review_fields if field.status == ExtractedFieldStatus.UNMAPPED])
        return {
            "review_field_count": len(review_fields),
            "found_field_count": len(found_fields),
            "excluded_field_count": max(0, len(all_fields) - len(relevant_fields)),
            "missing_high_priority_count": missing_high,
            "missing_medium_priority_count": missing_medium,
            "missing_low_priority_count": missing_low,
            "low_confidence_count": low_confidence,
            "unmapped_count": unmapped,
        }

    @staticmethod
    def source_context_sha256(filing) -> str:
        return hashlib.sha256(json.dumps([filing.s3_key,filing.package_documents,filing.field_rule_set_version],
            sort_keys=True,default=str).encode()).hexdigest()

    @staticmethod
    def current_preservation_context(filing, field: ExtractedField, review: FTWilliamsReview, current_value: str) -> str:
        """Bind a no-write decision to source, rules, destination and vendor value."""
        context = {
            "filing_id": filing.id if filing else review.filing_id, "field_id": field.id,
            "source": FTWilliamsReviewService.source_context_sha256(filing) if filing else review.source_context_sha256,
            "field": [field.value, field.proposed_value, field.form_type, field.source_document_type,
                      field.mapped_rule_key, field.xml_tag, field.ftw_field],
            "target": [review.ftw_customer_id, review.ftw_plan_id, review.year, review.ftw_seq_no],
            "current": current_value,
        }
        return hashlib.sha256(json.dumps(context, sort_keys=True, default=str).encode()).hexdigest()

    @classmethod
    def _apply_preserved_current_decisions(cls, filing, fields: list[ExtractedField], review: FTWilliamsReview) -> None:
        if filing is not None:
            review.source_context_sha256 = cls.source_context_sha256(filing)
        if not review.source_context_sha256:
            return
        by_id = {field.id: field for field in fields}
        for comparison in review.fields:
            field = by_id.get(comparison.field_id)
            from app.services.question_11_policy import is_question_11
            if field and is_question_11(field):
                continue
            if not field or not field.keep_current_context or not comparison.current_value.strip():
                continue
            context = cls.current_preservation_context(filing, field, review, comparison.current_value)
            if field.keep_current_context != context:
                continue
            comparison.decision = FTWFieldDecision.KEEP_CURRENT
            comparison.proposed_value = comparison.current_value
            comparison.changed = False
            comparison.update_included = False
            comparison.validation_blocking = False
            comparison.blocking_category = None
            comparison.validation_status = "VALID"
            comparison.validation_message = None
            comparison.update_exclusion_reason = "Audited Keep Current decision; no replacement value will be sent."
            comparison.decision_reason = comparison.update_exclusion_reason

    @staticmethod
    def _review_decision_count_updates(review: FTWilliamsReview) -> dict:
        review.decision_policy_version = POLICY_VERSION
        fields = [field for field in review.fields if not is_retired_field(field) and field_owner(field) != 'BROKERS']
        field_conflicts = sum(
            1 for field in fields if field.decision == FTWFieldDecision.CONFLICT
        )
        blocked_fields = sum(
            1 for field in fields if field.decision == FTWFieldDecision.BLOCKED
        )
        unresolved_plan_year = int(bool(review.plan_year_conflict and not review.plan_year_resolution))
        if any(f.decision == FTWFieldDecision.CONFLICT and f.rule_key in COUPLED_YEAR_KEYS for f in fields):
            unresolved_plan_year = 0  # Already represented by the actual date fields.
        return {
            # Technical prerequisites are reported separately from decisions.
            "skipped_broker_count": sum(a.get('action')=='SKIPPED' for a in
                getattr(review.schedule_a_broker_roster,'merge_actions',[]) or []),
            "decision_required_count": field_conflicts + unresolved_plan_year,
            "blocked_field_count": blocked_fields,
            "will_update_count": sum(
                1 for field in fields if field.decision == FTWFieldDecision.WILL_UPDATE
            ),
            "kept_current_count": sum(
                1 for field in fields if field.decision == FTWFieldDecision.KEEP_CURRENT
            ),
            "skipped_empty_count": sum(
                1 for field in fields if field.decision == FTWFieldDecision.SKIP_EMPTY
            ),
            "unchanged_count": sum(
                1 for field in fields if field.decision == FTWFieldDecision.NO_CHANGE
            ),
        }

    @staticmethod
    def _automatic_field_state(fields: list[ExtractedField]) -> dict[str, ExtractedField]:
        return {
            field.id: field.model_copy(deep=True)
            for field in fields
            if field.id
        }

    @staticmethod
    async def _persist_automatic_field_changes(
        repo,
        filing_id: str,
        before: dict[str, ExtractedField],
        fields: list[ExtractedField],
    ) -> None:
        from app.services.question_11_policy import is_question_11
        for field in fields:
            if field.shared_decision_id:
                continue  # Scoped choices are rebound on each fresh comparison, never persisted as source edits.
            original = before.get(field.id)
            if not original or ((original.status == ExtractedFieldStatus.EDITED or original.keep_current_context)
                                and not is_question_11(field)):
                continue
            state_keys = {"proposed_value", "status", "status_reason", "confidence", "page", "source_text"}
            if original.model_dump(include=state_keys) == field.model_dump(include=state_keys):
                continue
            saved = await repo.update_field(
                filing_id,
                field.id,
                field.proposed_value,
                status=field.status,
                status_reason=field.status_reason,
                confidence=field.confidence,
                keep_current_context=original.keep_current_context if is_question_11(field) else None,
                verified_evidence=SourceEvidence(page=field.page, source_text=field.source_text),
                expected_field=original,
            )
            if saved is None:
                raise ValueError("An extracted field changed during automatic verification. Refresh the review before continuing.")
            field.updated_at = saved.updated_at

    async def send_approved_update(self, filing_id: str, payload: FTWilliamsSendUpdateRequest, *, admission_check=None) -> FTWilliamsReview | None:
        from app.services.import_outbox import assert_import_not_refreshing
        await assert_import_not_refreshing(get_repository(), filing_id)
        from app.services.field_decisions import FieldDecisionService
        if await FieldDecisionService(get_repository()).pending(filing_id):
            from app.services.ftw_send_operations import FTWPlanBusy
            raise FTWPlanBusy('A field choice is still being verified. Wait before sending.')
        repo = get_repository()
        filing = await repo.get_filing(filing_id)
        if not filing:
            raise ValueError("Filing not found")
        selected_ids = payload.selected_field_ids or []
        from app.services.ftw_attachment_count import AttachmentCountService
        settings = get_settings()
        current = await repo.get_ftwilliams_review(filing_id)
        key = AttachmentCountService.plan_key(current) if current else None
        lease_id = str(uuid4())
        acquired = False
        heartbeat = None
        if key:
            acquired = await repo.try_acquire_ftw_plan_lease(key, lease_id, settings.ftw_automation_lease_seconds)
            if not acquired:
                from app.services.ftw_send_operations import FTWPlanBusy
                raise FTWPlanBusy('Another update is processing this FT Williams plan year. Please retry after it finishes.')
            from app.services.ftw_send_operations import renew_plan_lease
            heartbeat = asyncio.create_task(renew_plan_lease(repo,key,lease_id,
                settings.ftw_automation_lease_seconds,asyncio.current_task()))
        try:
            if admission_check:
                await admission_check()
            result = await self.approve_and_update(
                filing_id, reason=payload.reason, send_to_ftw=True,
                refresh_current_before_update=payload.refresh_current_before_update,
                run_edit_checks=payload.run_edit_checks, selected_field_ids=selected_ids,
                include_broker_updates=payload.include_broker_updates,
            )
            if result and result.update_verification_success and settings.ftw_attachment_count_sync_enabled:
                await self.maintain_attachment_count(filing_id, repo=repo, settings=settings,
                                                     owned_plan_key=key if acquired else None,
                                                     owned_plan_lease_id=lease_id if acquired else None)
                result = await repo.get_ftwilliams_review(filing_id) or result
            return result
        finally:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if acquired:
                await repo.release_ftw_plan_lease(key, lease_id)

    async def maintain_attachment_count(self, filing_id, *, repo, settings, owned_plan_key=None, owned_plan_lease_id=None):
        # Count maintenance is independent of already verified ordinary/broker
        # updates. A database or vendor failure must not relabel those as failed.
        from app.services.ftw_attachment_count import AttachmentCountService
        try:
            return await AttachmentCountService(repo, self, settings).sync(
                filing_id, owned_plan_key=owned_plan_key, owned_plan_lease_id=owned_plan_lease_id)
        except Exception:
            return None

    async def dismiss_active_failure(self, filing_id: str, reason: str) -> FTWilliamsReview:
        repo = get_repository()
        review = await repo.get_ftwilliams_review(filing_id)
        if not review:
            raise ValueError("FT Williams review not found")
        legacy_active = bool(
            review.failure_dismissed_at is None
            and review.status in {
                FTWilliamsReviewStatus.UPDATE_FAILED,
                FTWilliamsReviewStatus.UPDATE_UNKNOWN,
            }
        )
        if not review.active_failure and not legacy_active:
            unresolved_audits = await repo.list_unresolved_ftwilliams_failure_audits()
            legacy_active = any(audit.filing_id == filing_id for audit in unresolved_audits)
        if not review.active_failure and not legacy_active:
            raise ValueError("No active FT Williams failure to dismiss")
        dismissed_reason = reason.strip() or "Dismissed by operator"
        review.active_failure = False
        review.active_failure_type = None
        review.active_failure_issue_count = None
        review.active_failure_issue_groups = []
        review.failure_dismissed_at = datetime.utcnow()
        review.failure_dismissed_reason = dismissed_reason
        await repo.upsert_ftwilliams_review(review)
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_FAILURE_DISMISSED",
                message="FT Williams update failure was manually dismissed from the active queue.",
                details={
                    "reason": dismissed_reason,
                    "error": review.active_failure_reason or review.error_message,
                    "error_code": (
                        review.active_failure_client_error.code
                        if review.active_failure_client_error
                        else review.client_error.code if review.client_error else None
                    ),
                },
            )
        )
        return review

    async def _prepare_plan_lookup(
        self,
        filing,
        fields: list[ExtractedField],
        *,
        send_queries: bool,
        configured: bool,
    ) -> FTWilliamsPlanLookup:
        identifiers = await self._plan_lookup_identifiers(fields, filing)
        lookup = FTWilliamsPlanLookup(**identifiers)
        repo = get_repository()
        recovered_mapping: FTWilliamsPlanMapping | None = None

        if not lookup.company_employer_id or not lookup.plan_number:
            saved_matches = await self._verified_saved_plan_mappings_for_lookup(lookup, repo)
            if len(saved_matches) > 1:
                lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
                lookup.matches = [self._mapping_match(mapping) for mapping in saved_matches]
                lookup.error_message = (
                    "More than one verified saved FT Williams plan matches this client and year. "
                    "Choose the exact plan before continuing."
                )
                return lookup
            if saved_matches:
                recovered_mapping = saved_matches[0]
                lookup.company_employer_id = recovered_mapping.company_employer_id
                lookup.plan_number = recovered_mapping.plan_number
                lookup.year = lookup.year or recovered_mapping.year
                lookup.plan_name = lookup.plan_name or recovered_mapping.plan_name
                lookup.sponsor_name = lookup.sponsor_name or recovered_mapping.sponsor_name
            else:
                lookup.status = FTWilliamsPlanLookupStatus.MISSING_IDENTIFIERS
                lookup.error_message = "Plan lookup needs sponsor EIN and plan number from Schedule A or the plan worksheet."
                return lookup

        derived_identity = self._derived_customer_plan_identity(lookup)
        lookup.matched_identity = derived_identity or None
        if not derived_identity:
            lookup.status = FTWilliamsPlanLookupStatus.MISSING_IDENTIFIERS
            lookup.error_message = "Plan lookup needs sponsor EIN and plan number before deriving FT Williams CustomerID/PlanID."
            return lookup

        stored_mapping = recovered_mapping or await repo.get_ftwilliams_plan_mapping(
            lookup.company_employer_id,
            lookup.plan_number,
            self._plan_name_key(lookup.plan_name),
        )
        if stored_mapping:
            lookup.year = lookup.year or stored_mapping.year
            mapping_identity = self._identity_from_mapping(stored_mapping)
            lookup.matches = [self._mapping_match(stored_mapping)]
            lookup.matched_identity = {**derived_identity, **mapping_identity}
            lookup.ftw_browser_customer_id = stored_mapping.ftw_browser_customer_id
            lookup.ftw_browser_plan_id = stored_mapping.ftw_browser_plan_id
            lookup.browser_mapping_confirmed = stored_mapping.browser_mapping_confirmed
            lookup.status = FTWilliamsPlanLookupStatus.MATCHED
            lookup.error_message = None
            if not send_queries:
                return lookup
            if not configured:
                lookup.status = FTWilliamsPlanLookupStatus.FAILED
                lookup.error_message = "FT Williams endpoint and KeyID must be configured before validating the saved plan mapping."
                return lookup

            # A saved mapping can become stale when FT Williams copies plans,
            # rotates an account, or exposes different browser and ftwLink IDs.
            # Revalidate it before current-data queries so an invalid API pair
            # cannot be mistaken for a missing current-year Schedule A.
            validation_payload = FTWilliamsQueryRequest(
                operation="query_plan",
                send=True,
                **mapping_identity,
            )
            try:
                validation_response = await self.ftwilliams.run_query(validation_payload)
            except (OSError, ValueError) as exc:
                validation_response = None
                validation_error = str(exc)
            else:
                validation_error = (
                    validation_response.error
                    or self._status_error(validation_response.statuses)
                    or "The saved FT Williams plan mapping is no longer valid."
                )
                lookup.request_xml = validation_response.request_xml
                lookup.response_xml = validation_response.raw_response

            if validation_response and validation_response.success and validation_response.statuses:
                successful_status = next(
                    (status for status in validation_response.statuses if str(status.error_code or "") == "0"),
                    validation_response.statuses[0],
                )
                validated_match = self._plan_status_match(successful_status, lookup, derived_identity)
                validated_identity = {
                    **derived_identity,
                    **mapping_identity,
                    **self._identity_from_status(successful_status),
                }
                lookup.matches = [validated_match]
                lookup.matched_identity = validated_identity
                lookup.status = FTWilliamsPlanLookupStatus.MATCHED
                lookup.error_message = None
                await self._persist_plan_mapping(lookup, repo, validated_match, source=stored_mapping.source)
                return lookup

            batch_error = await self._try_plan_ids_batch_lookup(lookup, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            if lookup.status != FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES:
                lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
            lookup.error_message = "; ".join(filter(None, [validation_error, batch_error]))
            return lookup

        payload = FTWilliamsQueryRequest(
            operation="query_plan",
            customer_id=derived_identity["customer_id"],
            plan_id=derived_identity["plan_id"],
            send=send_queries,
        )
        try:
            lookup.request_xml = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(payload))
        except ValueError as exc:
            lookup.status = FTWilliamsPlanLookupStatus.FAILED
            lookup.error_message = str(exc)
            return lookup

        if not send_queries:
            lookup.status = FTWilliamsPlanLookupStatus.REQUEST_READY
            return lookup

        if not configured:
            lookup.status = FTWilliamsPlanLookupStatus.FAILED
            lookup.error_message = "FT Williams endpoint and KeyID must be configured before plan lookup."
            return lookup

        response = await self.ftwilliams.run_query(payload)
        lookup.request_xml = response.request_xml
        lookup.response_xml = response.raw_response

        if response.error:
            archive_error = await self._try_archive_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            lookup.status = FTWilliamsPlanLookupStatus.FAILED
            lookup.error_message = "; ".join(filter(None, [response.error, archive_error]))
            return lookup
        if response.statuses and not response.success:
            plan_error = (
                self._status_error(response.statuses)
                or "No FT Williams plan matched the derived CustomerID/PlanID from extracted EIN and plan number."
            )
            fallback_error = await self._try_same_customer_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            archive_error = await self._try_archive_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            batch_error = await self._try_plan_ids_batch_lookup(lookup, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            if lookup.status != FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES:
                lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
            lookup.error_message = "; ".join(filter(None, [plan_error, fallback_error, archive_error, batch_error]))
            return lookup
        if not response.raw_response:
            archive_error = await self._try_archive_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            batch_error = await self._try_plan_ids_batch_lookup(lookup, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            lookup.status = FTWilliamsPlanLookupStatus.FAILED
            lookup.error_message = "; ".join(
                filter(None, ["FT Williams plan lookup did not return a response.", archive_error, batch_error])
            )
            return lookup

        if not response.success or not response.statuses:
            plan_error = (
                self._status_error(response.statuses)
                or "No FT Williams plan matched the derived CustomerID/PlanID from extracted EIN and plan number."
            )
            fallback_error = await self._try_same_customer_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            archive_error = await self._try_archive_plan_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            batch_error = await self._try_plan_ids_batch_lookup(lookup, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return lookup
            if lookup.status != FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES:
                lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
            lookup.error_message = "; ".join(filter(None, [plan_error, fallback_error, archive_error, batch_error]))
            return lookup

        success_status = next((status for status in response.statuses if str(status.error_code or "") == "0"), response.statuses[0])
        matched_plan = self._plan_status_match(success_status, lookup, derived_identity)
        lookup.matches = [matched_plan]
        lookup.matched_identity = {
            **derived_identity,
            **self._identity_from_status(success_status),
        }
        if self._has_plan_identity(lookup.matched_identity or {}):
            lookup.status = FTWilliamsPlanLookupStatus.MATCHED
            lookup.error_message = None
            await self._persist_plan_mapping(lookup, repo, matched_plan, source="PLAN_DATA")
            return lookup

        lookup.status = FTWilliamsPlanLookupStatus.FOUND_NO_FTW_IDS
        lookup.error_message = "PlanData lookup succeeded, but FT Williams did not return usable plan identifiers."
        return lookup

    def _should_preserve_authoritative_plan_lookup(
        self,
        prepared: FTWilliamsPlanLookup,
        existing: FTWilliamsPlanLookup,
    ) -> bool:
        authoritative_statuses = {
            FTWilliamsPlanLookupStatus.MATCHED,
            FTWilliamsPlanLookupStatus.FOUND_NO_FTW_IDS,
            FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES,
            FTWilliamsPlanLookupStatus.NOT_FOUND,
            FTWilliamsPlanLookupStatus.FAILED,
        }
        if prepared.status != FTWilliamsPlanLookupStatus.REQUEST_READY:
            return False
        if existing.status not in authoritative_statuses:
            return False
        return (
            self._normalize_ein_digits(prepared.company_employer_id)
            == self._normalize_ein_digits(existing.company_employer_id)
            and self._normalize_plan_number(prepared.plan_number)
            == self._normalize_plan_number(existing.plan_number)
            and self._normalize_year(prepared.year) == self._normalize_year(existing.year)
        )

    def _authoritative_plan_lookup_error(self, lookup: FTWilliamsPlanLookup) -> str | None:
        if lookup.status in {
            FTWilliamsPlanLookupStatus.FOUND_NO_FTW_IDS,
            FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES,
            FTWilliamsPlanLookupStatus.NOT_FOUND,
            FTWilliamsPlanLookupStatus.FAILED,
        }:
            return lookup.error_message
        return None

    async def _shared_plan_lookup(
        self,
        filing,
        fields: list[ExtractedField],
        *,
        configured: bool,
    ) -> FTWilliamsPlanLookup:
        """Single-flight identical plan lookups during bulk automatic intake."""
        identifiers = await self._plan_lookup_identifiers(fields, filing)
        settings = get_settings()
        key = (
            str(settings.ftwlink_endpoint_url or ""),
            str(getattr(filing, "workspace_id", None) or ""),
            str(identifiers.get("company_employer_id") or ""),
            str(identifiers.get("plan_number") or ""),
            str(identifiers.get("year") or ""),
            str(identifiers.get("plan_name") or ""),
            str(identifiers.get("company_state") or ""),
            *tuple(identifiers.get("company_name_candidates") or ()),
        )
        now = time.monotonic()
        ttl = max(0, settings.ftw_snapshot_ttl_seconds)
        cached = _PLAN_LOOKUP_CACHE.get(key)
        if cached and now - cached[0] <= ttl:
            return deepcopy(cached[1])

        if key in _PLAN_LOOKUP_INFLIGHT:
            return deepcopy(await _PLAN_LOOKUP_INFLIGHT[key])

        task = asyncio.create_task(
            self._prepare_plan_lookup(
                filing,
                fields,
                send_queries=True,
                configured=configured,
            )
        )
        _PLAN_LOOKUP_INFLIGHT[key] = task
        try:
            lookup = await task
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                _PLAN_LOOKUP_CACHE[key] = (time.monotonic(), deepcopy(lookup))
            return deepcopy(lookup)
        finally:
            if _PLAN_LOOKUP_INFLIGHT.get(key) is task:
                _PLAN_LOOKUP_INFLIGHT.pop(key, None)

    async def _try_same_customer_plan_lookup(
        self,
        lookup: FTWilliamsPlanLookup,
        derived_identity: dict[str, str],
        repo,
    ) -> str | None:
        customer_id = derived_identity.get("customer_id")
        if not customer_id or derived_identity.get("plan_id") == customer_id:
            return None

        payload = FTWilliamsQueryRequest(
            operation="query_plan",
            customer_id=customer_id,
            plan_id=customer_id,
            send=True,
        )
        try:
            request_xml = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(payload))
        except ValueError as exc:
            return str(exc)

        lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, request_xml]))
        response = await self.ftwilliams.run_query(payload)
        if response.request_xml and response.request_xml != request_xml:
            lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, response.request_xml]))
        if response.raw_response:
            lookup.response_xml = "\n\n".join(filter(None, [lookup.response_xml, response.raw_response]))

        if response.error:
            return response.error
        if not response.success or not response.statuses:
            return self._status_error(response.statuses) or "PlanData fallback with CustomerID as PlanID did not find a matching plan."

        success_status = next((status for status in response.statuses if str(status.error_code or "") == "0"), response.statuses[0])
        match = self._plan_status_match(success_status, lookup, {"customer_id": customer_id, "plan_id": customer_id})
        lookup.matches = [match]
        lookup.matched_identity = {
            "customer_id": customer_id,
            "plan_id": customer_id,
            **self._identity_from_status(success_status),
        }
        if not self._has_plan_identity(lookup.matched_identity or {}):
            return "PlanData fallback found the plan but did not return usable identifiers."

        lookup.status = FTWilliamsPlanLookupStatus.MATCHED
        lookup.error_message = None
        await self._persist_plan_mapping(lookup, repo, match, source="PLAN_ID_FALLBACK")
        return None

    async def _try_archive_plan_lookup(
        self,
        lookup: FTWilliamsPlanLookup,
        derived_identity: dict[str, str],
        repo,
    ) -> str | None:
        payload = FTWilliamsQueryRequest(
            operation="archive_5500_get_data",
            company_employer_id=lookup.company_employer_id,
            plan_number=lookup.plan_number,
            send=True,
        )
        try:
            request_xml = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(payload))
        except ValueError as exc:
            return str(exc)

        lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, request_xml]))
        response = await self.ftwilliams.run_query(payload)
        if response.request_xml and response.request_xml != request_xml:
            lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, response.request_xml]))
        if response.raw_response:
            lookup.response_xml = "\n\n".join(filter(None, [lookup.response_xml, response.raw_response]))

        if response.error:
            return response.error
        if not response.raw_response:
            return "Archive5500 lookup did not return a response."

        matches = self.ftwilliams.parse_archive_lookup_response(response.raw_response)
        lookup.matches = self._plan_lookup_matches(matches, lookup)
        if not lookup.matches:
            name_lookup_error = await self._try_archive_name_lookup(lookup, derived_identity, repo)
            if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
                return None
            archive_error = self._status_error(response.statuses) or "Archive5500 lookup did not find a matching plan."
            return "; ".join(filter(None, [archive_error, name_lookup_error]))
        if len(lookup.matches) > 1:
            lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
            return "Archive5500 lookup returned multiple possible plan matches."

        match = lookup.matches[0]
        match_identity = self._identity_from_lookup_match(match)
        lookup.matched_identity = {**derived_identity, **match_identity}
        if not self._has_plan_identity(lookup.matched_identity or {}):
            return "Archive5500 lookup found the plan but did not return usable CustomerID/PlanID or FTW IDs."

        lookup.status = FTWilliamsPlanLookupStatus.MATCHED
        lookup.error_message = None
        await self._persist_plan_mapping(lookup, repo, match, source="ARCHIVE_LOOKUP")
        return None

    async def _try_archive_name_lookup(
        self,
        lookup: FTWilliamsPlanLookup,
        derived_identity: dict[str, str],
        repo,
    ) -> str | None:
        company_names = self._company_name_candidates(lookup)
        if not company_names:
            return "Archive5500 name lookup needs a sponsor or plan name."

        errors: list[str] = []
        for company_name in company_names:
            payload = FTWilliamsQueryRequest(
                operation="archive_5500_ein_lookup",
                company_name=company_name,
                company_state=lookup.company_state,
                send=True,
            )
            try:
                request_xml = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(payload))
            except ValueError as exc:
                errors.append(str(exc))
                continue

            lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, request_xml]))
            response = await self.ftwilliams.run_query(payload)
            if response.request_xml and response.request_xml != request_xml:
                lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, response.request_xml]))
            if response.raw_response:
                lookup.response_xml = "\n\n".join(filter(None, [lookup.response_xml, response.raw_response]))

            if response.error:
                errors.append(response.error)
                continue
            if not response.raw_response:
                errors.append(f"Archive5500 name lookup for {company_name!r} did not return a response.")
                continue

            matches = self.ftwilliams.parse_archive_lookup_response(response.raw_response)
            lookup.matches = self._plan_lookup_matches(matches, lookup)
            if not lookup.matches:
                errors.append(
                    self._status_error(response.statuses)
                    or f"Archive5500 name lookup for {company_name!r} did not find a matching plan."
                )
                continue
            if len(lookup.matches) > 1:
                lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
                return f"Archive5500 name lookup for {company_name!r} returned multiple possible plan matches."

            match = lookup.matches[0]
            match_identity = self._identity_from_lookup_match(match)
            lookup.matched_identity = {**derived_identity, **match_identity}
            if not self._has_plan_identity(lookup.matched_identity or {}):
                errors.append(
                    f"Archive5500 name lookup for {company_name!r} found the plan but did not return usable CustomerID/PlanID or FTW IDs."
                )
                continue

            lookup.status = FTWilliamsPlanLookupStatus.MATCHED
            lookup.error_message = None
            await self._persist_plan_mapping(lookup, repo, match, source="ARCHIVE_NAME_LOOKUP")
            return None

        return "; ".join(errors) if errors else "Archive5500 name lookup did not find a matching plan."

    async def _try_plan_ids_batch_lookup(self, lookup: FTWilliamsPlanLookup, repo) -> str | None:
        """Resolve real FT Williams IDs without assuming CustomerID equals EIN.

        CustomerID and PlanID are user-defined in FT Williams. PlanIDs_Batch
        is therefore the authoritative discovery fallback when legacy lookups
        cannot locate the extracted EIN/plan number.
        """
        payload = FTWilliamsQueryRequest(operation="plan_ids_batch", send=True)
        try:
            request_xml = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(payload))
        except ValueError as exc:
            return str(exc)

        lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, request_xml]))
        response = await self.ftwilliams.run_query(payload)
        if response.request_xml and response.request_xml != request_xml:
            lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, response.request_xml]))
        if response.error:
            return response.error
        if not response.raw_response:
            return "PlanIDs_Batch did not return a response."

        records = self.ftwilliams.parse_plan_ids_batch_response(response.raw_response)
        if not records:
            return self._status_error(response.statuses) or "PlanIDs_Batch returned no accessible plans."

        direct_matches = [record for record in records if self._plan_lookup_score(record, lookup) >= 8]
        if len(direct_matches) == 1:
            self._append_plan_ids_batch_summary(lookup, len(records), direct_matches[0])
            return await self._accept_plan_ids_batch_match(lookup, repo, direct_matches[0])
        if len(direct_matches) > 1:
            self._append_plan_ids_batch_summary(lookup, len(records))
            lookup.matches = direct_matches
            lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
            return "PlanIDs_Batch returned multiple plans with the extracted EIN and plan number."

        lookup_ein = self._normalize_ein_digits(lookup.company_employer_id)
        lookup_number = self._normalize_plan_number(lookup.plan_number)
        if len(lookup_ein) == 9 and lookup_number:
            identity_matches = [
                record for record in records
                if self._normalize_ein_digits(record.get("CompanyEmployerID")) == lookup_ein
                and self._normalize_plan_number(record.get("PlanNumber")) == lookup_number
            ]
            if len(identity_matches) > 1:
                self._append_plan_ids_batch_summary(lookup, len(records))
                lookup.matches = identity_matches
                lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
                return "PlanIDs_Batch returned multiple plans with the extracted EIN and plan number."
            if identity_matches:
                match = identity_matches[0]
                if self._plan_names_differ_by_dba(lookup.plan_name, match.get("PlanLine1") or match.get("PlanName")):
                    self._append_plan_ids_batch_summary(lookup, len(records), match)
                    return await self._accept_plan_ids_batch_match(lookup, repo, match)
                if await self._verify_exact_batch_plan_pair(lookup, match):
                    self._append_plan_ids_batch_summary(lookup, len(records), match)
                    return await self._accept_plan_ids_batch_match(
                        lookup, repo, match, source="PLAN_IDS_BATCH_VERIFIED_EIN_AND_PLAN_NUMBER",
                    )
                self._append_plan_ids_batch_summary(lookup, len(records))
                lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
                return "FT Williams could not verify the plan found by sponsor EIN and plan number."

        probe_limit = max(1, min(50, get_settings().ftw_plan_lookup_probe_limit))
        ranked_candidates = sorted(
            (
                (self._plan_ids_probe_score(record, lookup), index, record)
                for index, record in enumerate(records)
            ),
            key=lambda item: (-item[0], item[1]),
        )
        if len(records) == 1:
            probe_records = records
        else:
            probe_records = [record for score, _, record in ranked_candidates if score > 0][:probe_limit]
        if not probe_records:
            self._append_plan_ids_batch_summary(lookup, len(records))
            lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
            return (
                f"PlanIDs_Batch returned {len(records)} plans but none matched the extracted plan metadata. "
                "Select the FT Williams plan manually."
            )

        probed_entries: list[tuple[dict[str, str], str | None, str | None]] = []
        errors: list[str] = []
        concurrency = max(1, min(20, get_settings().ftw_slot_query_concurrency))

        async def probe(record: dict[str, str]):
            identity = self._identity_from_lookup_match(record)
            if not self._has_plan_identity(identity):
                return record, None, None, "PlanIDs_Batch returned an incomplete identifier pair."
            query = FTWilliamsQueryRequest(operation="query_plan", send=True, **identity)
            try:
                built_request = self.ftwilliams.mask_key_id(self.ftwilliams.build_request_xml(query))
            except ValueError as exc:
                return record, None, None, str(exc)
            result = await self.ftwilliams.run_query(query)
            return record, result, built_request, None

        for batch_start in range(0, len(probe_records), concurrency):
            batch_records = probe_records[batch_start : batch_start + concurrency]
            results = await asyncio.gather(*(probe(record) for record in batch_records))
            for record, result, built_request, probe_error in results:
                if probe_error:
                    errors.append(probe_error)
                if result is None:
                    continue
                if not result.success or not result.statuses:
                    error = result.error or self._status_error(result.statuses)
                    if error:
                        errors.append(error)
                    continue
                status = next(
                    (item for item in result.statuses if str(item.error_code or "") == "0"),
                    result.statuses[0],
                )
                match = dict(record)
                match.update(status.query_results or {})
                status_identity = self._identity_from_status(status)
                match.update(
                    {
                        "CustomerID": status_identity.get("customer_id") or match.get("CustomerID", ""),
                        "PlanID": status_identity.get("plan_id") or match.get("PlanID", ""),
                        "FTWCustomerID": status_identity.get("ftw_customer_id") or match.get("FTWCustomerID", ""),
                        "FTWPlanID": status_identity.get("ftw_plan_id") or match.get("FTWPlanID", ""),
                    }
                )
                if status.plan_name and not match.get("PlanName"):
                    match["PlanName"] = status.plan_name
                probed_entries.append(
                    (
                        {key: value for key, value in match.items() if value},
                        result.request_xml or built_request,
                        result.raw_response,
                    )
                )

            exact_entries = [entry for entry in probed_entries if self._plan_lookup_score(entry[0], lookup) >= 8]
            if len(exact_entries) == 1:
                match, selected_request, selected_response = exact_entries[0]
                self._append_plan_ids_batch_summary(lookup, len(records), match)
                self._append_plan_lookup_trace(lookup, selected_request, selected_response)
                return await self._accept_plan_ids_batch_match(lookup, repo, match)
            if len(exact_entries) > 1:
                self._append_plan_ids_batch_summary(lookup, len(records))
                lookup.matches = [entry[0] for entry in exact_entries]
                lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
                return "PlanIDs_Batch resolved multiple plans with the extracted EIN and plan number."

        probed_matches = [entry[0] for entry in probed_entries]
        partial = self._plan_lookup_matches(probed_matches, lookup)
        if len(partial) == 1:
            selected = next((entry for entry in probed_entries if entry[0] == partial[0]), None)
            self._append_plan_ids_batch_summary(lookup, len(records), partial[0])
            if selected:
                self._append_plan_lookup_trace(lookup, selected[1], selected[2])
            return await self._accept_plan_ids_batch_match(lookup, repo, partial[0])
        if len(partial) > 1:
            self._append_plan_ids_batch_summary(lookup, len(records))
            lookup.matches = partial
            lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
            return "PlanIDs_Batch returned multiple possible plan matches."
        if len(records) == 1:
            record = records[0]
            if (record.get("PlanLine1") or record.get("PlanName")) and self._plan_lookup_score(record, lookup) < 0:
                self._append_plan_ids_batch_summary(lookup, len(records))
                lookup.status = FTWilliamsPlanLookupStatus.NOT_FOUND
                return "PlanIDs_Batch did not verify the extracted plan. Select the FT Williams plan manually."
            self._append_plan_ids_batch_summary(lookup, len(records), record)
            return await self._accept_plan_ids_batch_match(lookup, repo, record)
        self._append_plan_ids_batch_summary(lookup, len(records))
        lookup.matches = probe_records
        lookup.status = FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES
        detail = "; ".join(errors[:3])
        return " ".join(
            filter(
                None,
                [
                    detail,
                    f"Checked {len(probe_records)} of {len(records)} filtered PlanIDs_Batch candidates without a verified match.",
                    "Select the FT Williams plan manually.",
                ],
            )
        )

    @staticmethod
    def _append_plan_ids_batch_summary(
        lookup: FTWilliamsPlanLookup,
        result_count: int,
        match: dict[str, str] | None = None,
    ) -> None:
        root = ET.Element("PlanIDsBatchSummary")
        ET.SubElement(root, "ResultCount").text = str(result_count)
        if match:
            selected = ET.SubElement(root, "SelectedPlan")
            for key in ["CustomerID", "PlanID", "FTWCustomerID", "FTWPlanID", "CompanyEmployerID", "PlanNumber"]:
                value = str(match.get(key) or "").strip()
                if value:
                    ET.SubElement(selected, key).text = value
        summary = ET.tostring(root, encoding="unicode")
        lookup.response_xml = "\n\n".join(filter(None, [lookup.response_xml, summary]))

    @staticmethod
    def _append_plan_lookup_trace(
        lookup: FTWilliamsPlanLookup,
        request_xml: str | None,
        response_xml: str | None,
    ) -> None:
        lookup.request_xml = "\n\n".join(filter(None, [lookup.request_xml, request_xml]))
        lookup.response_xml = "\n\n".join(filter(None, [lookup.response_xml, response_xml]))

    async def _verify_exact_batch_plan_pair(self, lookup: FTWilliamsPlanLookup, match: dict[str, str]) -> bool:
        """Verify access to the exact inventory pair before accepting a different plan name."""
        identity = self._identity_from_lookup_match(match)
        if not self._has_plan_identity(identity):
            return False
        try:
            response = await self.ftwilliams.run_query(FTWilliamsQueryRequest(operation="query_plan", send=True, **identity))
        except (OSError, ValueError):
            return False
        self._append_plan_lookup_trace(lookup, response.request_xml, response.raw_response)
        statuses = [status for status in response.statuses if status.error_code == "0" and status.query_results]
        if not response.success or len(statuses) != 1:
            return False
        status = statuses[0]
        returned = self._identity_from_status(status)
        if any(returned.get(key) and returned[key] != value for key, value in identity.items()):
            return False
        values = status.query_results
        if self._normalize_plan_number(values.get("PlanNumber")) != self._normalize_plan_number(lookup.plan_number):
            return False
        reported_ein = values.get("CompanyEmployerID") or values.get("EIN") or values.get("SPONS_DFE_EIN")
        return not reported_ein or self._normalize_ein_digits(reported_ein) == self._normalize_ein_digits(lookup.company_employer_id)

    async def _accept_plan_ids_batch_match(
        self,
        lookup: FTWilliamsPlanLookup,
        repo,
        match: dict[str, str],
        *,
        source: str = "PLAN_IDS_BATCH",
    ) -> str | None:
        identity = self._identity_from_lookup_match(match)
        if not self._has_plan_identity(identity):
            return "PlanIDs_Batch found a plan but did not return a complete identifier pair."
        lookup.matches = [match]
        lookup.matched_identity = identity
        lookup.status = FTWilliamsPlanLookupStatus.MATCHED
        lookup.error_message = None
        await self._persist_plan_mapping(lookup, repo, match, source=source)
        return None

    async def _persist_plan_mapping(self, lookup: FTWilliamsPlanLookup, repo, match: dict[str, str], *, source: str) -> None:
        plan_name = match.get("PlanLine1") or match.get("PlanName") or lookup.plan_name
        binding_name = lookup.plan_name if source == "PLAN_IDS_BATCH_VERIFIED_EIN_AND_PLAN_NUMBER" else None
        plan_name_key = self._plan_name_key(binding_name or plan_name)
        existing = await repo.get_ftwilliams_plan_mapping(
            lookup.company_employer_id,
            lookup.plan_number,
            plan_name_key,
        )
        existing_browser_mapping = bool(
            existing
            and existing.browser_mapping_confirmed
            and existing.ftw_browser_customer_id
            and existing.ftw_browser_plan_id
        )
        if existing_browser_mapping:
            browser_customer_id = existing.ftw_browser_customer_id
            browser_plan_id = existing.ftw_browser_plan_id
            browser_mapping_confirmed_at = existing.browser_mapping_confirmed_at
        else:
            matched_identity = lookup.matched_identity or self._identity_from_lookup_match(match)
            browser_customer_id = self._clean_identifier(matched_identity.get("ftw_customer_id"))
            browser_plan_id = self._clean_identifier(matched_identity.get("ftw_plan_id"))
            browser_mapping_confirmed_at = datetime.utcnow() if browser_customer_id and browser_plan_id else None

        lookup.ftw_browser_customer_id = browser_customer_id
        lookup.ftw_browser_plan_id = browser_plan_id
        lookup.browser_mapping_confirmed = bool(browser_customer_id and browser_plan_id)
        await repo.upsert_ftwilliams_plan_mapping(
            FTWilliamsPlanMapping(
                company_employer_id=lookup.company_employer_id,
                plan_number=lookup.plan_number,
                year=lookup.year,
                plan_name=plan_name,
                plan_name_key=plan_name_key,
                sponsor_name=match.get("CompanyName") or lookup.sponsor_name,
                source=source,
                ftw_browser_customer_id=browser_customer_id,
                ftw_browser_plan_id=browser_plan_id,
                browser_mapping_confirmed=lookup.browser_mapping_confirmed,
                browser_mapping_confirmed_at=browser_mapping_confirmed_at,
                **(lookup.matched_identity or {}),
            )
        )

    async def _query_current_values_for_target_year(
        self,
        fields: list[ExtractedField],
        query_payload_base: dict,
        existing_review: FTWilliamsReview | None,
        *,
        reuse_current_snapshot: bool = False,
        source_group_benefit: str | None = None,
        verified_group_target: str | None = None,
    ) -> dict:
        target_year = str(query_payload_base.get("year") or "").strip()
        result = await self._run_current_queries_for_year(
            fields,
            query_payload_base,
            existing_review,
            reuse_current_snapshot=reuse_current_snapshot,
            source_group_benefit=source_group_benefit,
            **({'verified_group_target':verified_group_target} if verified_group_target else {}),
        )
        expects_form_5500 = any(field.form_type == FormType.FORM_5500 for field in fields)
        expects_schedule_a = any(field.form_type == FormType.SCHEDULE_A for field in fields)
        missing_required_record = (
            not result["current_query_failed"]
            and (
                (expects_schedule_a and not result["schedule_a_candidates"])
                or (not expects_schedule_a and expects_form_5500 and not result["form_5500_current"])
            )
        )
        current_year_exists = bool(
            result["schedule_a_candidates"]
            if expects_schedule_a
            else result["form_5500_current"]
        )
        result["comparison_year"] = target_year if current_year_exists else None
        result["comparison_year_source"] = "CURRENT" if current_year_exists else None
        result["current_year_exists"] = current_year_exists
        result["bring_forward_required"] = missing_required_record
        if missing_required_record:
            record_name = "Form 5500" if result["form_5500_missing"] else "Schedule A"
            note = (
                f"The required current-year {target_year} FT Williams {record_name} is missing. "
                "Use FT Williams' native Bring Forward action, then refresh FTW data. "
                "No prior-year values were loaded into this comparison."
            )
            result["error_message"] = "; ".join(filter(None, [note, result["error_message"]]))
        return result

    async def confirm_prior_year_form_5500(self, review: FTWilliamsReview) -> bool:
        """Verify the source Form 5500 before creating a current-year filing."""
        year = self._normalize_year(review.year)
        lookup = review.plan_lookup
        if not year or not lookup or not review.ftw_customer_id or not review.ftw_plan_id:
            return False
        response = await self.ftwilliams.run_query(FTWilliamsQueryRequest(
            operation="query_5500", send=True, year=str(int(year) - 1),
            ftw_customer_id=review.ftw_customer_id, ftw_plan_id=review.ftw_plan_id,
        ))
        if not response.success or len(response.statuses) != 1:
            return False
        current = {k.casefold(): v for k, v in response.statuses[0].query_results.items()}
        ein = self._normalize_ein_digits(current.get("sdein") or current.get("spons_dfe_ein"))
        number = self._normalize_plan_number(
            current.get("sponsdfeplannum") or current.get("spons_dfe_pn"),
        )
        return bool(ein and number and ein == self._normalize_ein_digits(lookup.company_employer_id)
                    and number == self._normalize_plan_number(lookup.plan_number))

    async def _run_current_queries_for_year(
        self,
        fields: list[ExtractedField],
        query_payload_base: dict,
        existing_review: FTWilliamsReview | None,
        *,
        reuse_current_snapshot: bool = False,
        source_group_benefit: str | None = None,
        verified_group_target: str | None = None,
    ) -> dict:
        from app.services.schedule_a_group_workflow import source_group_matching_fields,source_group_eligible_statuses
        matching_fields=source_group_matching_fields(fields,source_group_benefit)
        snapshot = await self._current_data_snapshot(
            query_payload_base,
            reuse=reuse_current_snapshot,
        )
        query_request_xmls: list[str] = list(snapshot["query_request_xmls"])
        query_response_xmls: list[str] = list(snapshot["query_response_xmls"])
        form_5500_current: dict[str, str] = dict(snapshot["form_5500_current"])
        schedule_a_current: dict[str, str] = {}
        matched_schedule_a: FTWilliamsStatusItem | None = None
        schedule_a_candidates: list[dict] = []
        schedule_a_records: list[dict] = []
        automatic_schedule_a_match: dict | None = None
        error_message: str | None = snapshot["form_5500_error"]
        schedule_statuses = deepcopy(snapshot["schedule_statuses"])
        schedule_a_error = snapshot["schedule_a_error"]
        existing_match = existing_review.schedule_a_match if existing_review else None
        existing_create_new = bool((existing_match or {}).get("create_new"))
        tied_schedule_a = False
        invalidate_automatic_create = False
        if schedule_statuses:
            schedule_a_candidates = self._schedule_candidate_payloads(schedule_statuses, matching_fields)
            schedule_a_records = self._schedule_record_payloads(schedule_statuses)
            group_statuses=source_group_eligible_statuses(schedule_statuses,source_group_benefit,
                existing_review,query_payload_base.get('year'),verified_sequence=verified_group_target)
            group_sequences={str(status.ftw_seq_no or '') for status in group_statuses}
            manual_sequence = (
                str((existing_match or {}).get("ftw_seq_no") or "").strip()
                if str((existing_match or {}).get("source") or "").upper() == "MANUAL"
                else ""
            )
            if existing_create_new:
                created_record = self._matching_existing_schedule_a_for_create(
                    matching_fields,
                    [record for record in schedule_a_records if str(record.get('ftw_seq_no') or '') in group_sequences],
                    expected_schedule_desc=str(
                        (existing_match or {}).get("schedule_desc")
                        or (existing_match or {}).get("description")
                        or ""
                    ),
                )
                created_sequence = str((created_record or {}).get("ftw_seq_no") or "").strip()
                matched_schedule_a = next(
                    (
                        status
                        for status in schedule_statuses
                        if created_sequence
                        and str(status.ftw_seq_no or "").strip() == created_sequence
                        and status.query_results
                    ),
                    None,
                )
                # Before the first successful create, no matching sequence
                # exists and the explicit create-new decision remains active.
                # After FT Williams creates it, the exact contract + carrier
                # identity safely reconciles the decision to the assigned row.
                schedule_a_error = None
                if (not matched_schedule_a and source_group_benefit
                        and (existing_match or {}).get('source')=='AUTO_NEW_SCHEDULE_A'
                        and not (existing_match or {}).get('new_target_confirmed')
                        and existing_review is not None and not existing_review.update_attempted_count
                        and not existing_review.update_response_xml):
                    ambiguous_created=self._matching_existing_schedule_a_for_create(fields,schedule_a_records,
                        expected_schedule_desc=str((existing_match or {}).get('schedule_desc') or ''))
                    if ambiguous_created and str(ambiguous_created.get('ftw_seq_no') or '') not in group_sequences:
                        existing_create_new=False
                        invalidate_automatic_create=True
                        schedule_a_error='The source-group benefit is not confirmed for the existing Schedule A. Select its destination before updating.'
                if (
                    not matched_schedule_a
                    and (existing_match or {}).get("source") == "AUTO_NEW_SCHEDULE_A"
                    and not (existing_match or {}).get("new_target_confirmed")
                    and str((existing_match or {}).get("schedule_desc") or "").strip()
                    and existing_review is not None
                    and not existing_review.update_attempted_count
                    and not existing_review.update_response_xml
                    and not existing_review.active_failure
                    and existing_review.status not in {
                        FTWilliamsReviewStatus.UPDATE_SENT,
                        FTWilliamsReviewStatus.UPDATE_FAILED,
                        FTWilliamsReviewStatus.UPDATE_UNKNOWN,
                    }
                    and any(
                        normalize_compare_value((record.get("query_results") or {}).get("ScheduleDesc"))
                        == normalize_compare_value((existing_match or {}).get("schedule_desc"))
                        for record in schedule_a_records
                    )
                ):
                    # Another filing may have used this generated description
                    # while this unsubmitted proposal was waiting. Generate a
                    # fresh unique label; never bind a different policy by name.
                    automatic_schedule_a_match = self._automatic_new_schedule_a_match(
                        fields, schedule_statuses, schedule_a_records,
                    )
            elif manual_sequence:
                # A reviewer-selected sequence is authoritative.  Refresh its
                # current values even when extracted identity fields differ;
                # those differences are exactly what the review must show.
                matched_schedule_a = next(
                    (
                        status
                        for status in schedule_statuses
                        if str(status.ftw_seq_no or "").strip() == manual_sequence
                        and status.query_results
                    ),
                    None,
                )
            elif not existing_create_new:
                top_matches = self._top_schedule_a_matches(matching_fields, group_statuses)
                tied_schedule_a = len(top_matches) > 1
                if len(top_matches) == 1:
                    matched_schedule_a = top_matches[0]
                elif not tied_schedule_a:
                    automatic_schedule_a_match = self._automatic_new_schedule_a_match(
                        fields,
                        schedule_statuses,
                        schedule_a_records,
                    )
                    if automatic_schedule_a_match:
                        existing_create_new = True
            schedule_a_current = matched_schedule_a.query_results if matched_schedule_a else {}
            if tied_schedule_a:
                schedule_a_error = "Multiple eligible FT Williams Schedule A records share the highest match score. Select the correct record to continue."
            elif not matched_schedule_a and not existing_create_new:
                schedule_a_error = schedule_a_error or (
                    "FT Williams Schedule A records were found, but none safely matched the extracted "
                    "carrier, EIN, NAIC, or contract. Select the correct existing record or create a new Schedule A."
                )
        else:
            schedule_a_error = schedule_a_error or "Schedule A query did not return a usable current schedule."
        if schedule_a_error:
            error_message = "; ".join(filter(None, [error_message, schedule_a_error]))

        expects_form_5500 = any(field.form_type == FormType.FORM_5500 for field in fields)
        expects_schedule_a = any(field.form_type == FormType.SCHEDULE_A for field in fields)
        has_preserved_schedule_set = bool(existing_create_new and schedule_statuses)
        has_any_current = bool(form_5500_current or schedule_a_current or has_preserved_schedule_set)
        # Query coverage and target selection are separate checks. A complete
        # returned Schedule A set is still complete when its records tie or no
        # policy is eligible. Keep the matching decision, rather than telling
        # the reviewer to refresh the same successfully loaded records forever.
        has_required_current = (not expects_form_5500 or bool(form_5500_current)) and (
            not expects_schedule_a or bool(schedule_statuses)
        )
        current_query_failed = bool(
            ((expects_form_5500 or (expects_schedule_a and not schedule_a_candidates))
             and snapshot["form_5500_query_failed"])
            or (expects_schedule_a and snapshot["schedule_a_query_failed"])
        )

        return {
            "query_request_xmls": query_request_xmls,
            "query_response_xmls": query_response_xmls,
            "form_5500_current": form_5500_current,
            "schedule_a_current": schedule_a_current,
            "matched_schedule_a": matched_schedule_a,
            "automatic_schedule_a_match": automatic_schedule_a_match,
            "invalidate_automatic_create": invalidate_automatic_create,
            "schedule_a_candidates": schedule_a_candidates,
            "schedule_a_records": schedule_a_records,
            "error_message": error_message,
            "current_query_success": has_any_current and not current_query_failed,
            "current_query_complete": has_required_current and not current_query_failed,
            "current_query_failed": current_query_failed,
            "form_5500_missing": bool(snapshot.get("form_5500_missing")),
        }

    async def _current_data_snapshot(self, query_payload_base: dict, *, reuse: bool) -> dict:
        key = self._current_data_snapshot_key(query_payload_base)
        now = time.monotonic()
        ttl = max(0, get_settings().ftw_snapshot_ttl_seconds)
        cached = _CURRENT_DATA_SNAPSHOT_CACHE.get(key)
        if reuse and cached and now - cached[0] <= ttl:
            return deepcopy(cached[1])

        if reuse and key in _CURRENT_DATA_SNAPSHOT_INFLIGHT:
            return deepcopy(await _CURRENT_DATA_SNAPSHOT_INFLIGHT[key])

        task = asyncio.create_task(self._fetch_current_data_snapshot(query_payload_base))
        if reuse:
            _CURRENT_DATA_SNAPSHOT_INFLIGHT[key] = task
        try:
            snapshot = await task
            if not snapshot["form_5500_query_failed"] and not snapshot["schedule_a_query_failed"]:
                _CURRENT_DATA_SNAPSHOT_CACHE[key] = (time.monotonic(), deepcopy(snapshot))
            return deepcopy(snapshot)
        finally:
            if reuse and _CURRENT_DATA_SNAPSHOT_INFLIGHT.get(key) is task:
                _CURRENT_DATA_SNAPSHOT_INFLIGHT.pop(key, None)

    async def _fetch_current_data_snapshot(self, query_payload_base: dict) -> dict:
        query_request_xmls: list[str] = []
        query_response_xmls: list[str] = []
        form_5500_current: dict[str, str] = {}

        query_5500 = await self.ftwilliams.run_query(
            FTWilliamsQueryRequest(operation="query_5500", send=True, **query_payload_base)
        )
        query_request_xmls.append(query_5500.request_xml)
        if query_5500.raw_response:
            query_response_xmls.append(query_5500.raw_response)
        if query_5500.success and query_5500.statuses:
            form_5500_current = query_5500.statuses[0].query_results
            form_5500_error = None
            form_5500_query_failed = False
        else:
            form_5500_error = (
                query_5500.error
                or self._status_error(query_5500.statuses)
                or "Form 5500 query did not succeed."
            )
            form_5500_query_failed = not self._response_explicitly_reports_missing(query_5500)

        schedule_statuses, schedule_request_xmls, schedule_response_xmls, schedule_a_error = (
            await self._query_schedule_a_statuses(query_payload_base)
        )
        query_request_xmls.extend(schedule_request_xmls)
        query_response_xmls.extend(schedule_response_xmls)
        return {
            "query_request_xmls": query_request_xmls,
            "query_response_xmls": query_response_xmls,
            "form_5500_current": form_5500_current,
            "form_5500_error": form_5500_error,
            "form_5500_query_failed": form_5500_query_failed,
            "form_5500_missing": self._response_explicitly_reports_missing(query_5500),
            "schedule_statuses": schedule_statuses,
            "schedule_a_error": schedule_a_error,
            "schedule_a_query_failed": bool(schedule_a_error),
        }

    def _current_data_snapshot_key(self, query_payload_base: dict) -> tuple[str, ...]:
        settings = get_settings()
        return (
            str(settings.ftwlink_endpoint_url or ""),
            str(query_payload_base.get("ftw_customer_id") or ""),
            str(query_payload_base.get("ftw_plan_id") or ""),
            str(query_payload_base.get("customer_id") or ""),
            str(query_payload_base.get("plan_id") or ""),
            str(query_payload_base.get("year") or ""),
        )

    def _matches_snapshot_target(self, review: FTWilliamsReview, current: dict) -> bool:
        previous = self._current_query_identity_from_review(review)
        if not previous.get("year") or previous["year"] != current.get("year"):
            return False
        ids = ("ftw_customer_id", "ftw_plan_id")
        if not all(previous.get(key) and current.get(key) for key in ids):
            ids = ("customer_id", "plan_id")
        return all(previous.get(key) and previous[key] == current.get(key) for key in ids)

    @staticmethod
    def _review_has_valid_current_snapshot(review: FTWilliamsReview) -> bool:
        return bool(
            review.current_year_exists
            and (
                review.form_5500_current_values
                or review.schedule_a_current_values
                or review.schedule_a_records
                or review.schedule_a_candidates
            )
        )

    @staticmethod
    def _response_explicitly_reports_missing(response) -> bool:
        statuses = list(response.statuses or [])
        return bool(statuses) and all(str(status.error_code or "") == "59" for status in statuses)

    async def _query_schedule_a_statuses(self, query_payload_base: dict) -> tuple[list[FTWilliamsStatusItem], list[str], list[str], str | None]:
        request_xmls: list[str] = []
        response_xmls: list[str] = []
        statuses: list[FTWilliamsStatusItem] = []
        errors: list[str] = []
        fatal_plan_error = False

        concurrency = max(1, min(20, get_settings().ftw_slot_query_concurrency))

        async def query_sequence(sequence: int):
            response = await self.ftwilliams.run_query(
                FTWilliamsQueryRequest(
                    operation="query_schedule_a",
                    send=True,
                    ftw_seq_no=str(sequence),
                    **query_payload_base,
                )
            )
            return sequence, response

        # Use deterministic batches. A fatal plan-level response stops the
        # next batch, preserving the old early-exit behavior while allowing
        # independent slots within each batch to overlap.
        for batch_start in range(1, 21, concurrency):
            batch = range(batch_start, min(21, batch_start + concurrency))
            responses = await asyncio.gather(*(query_sequence(sequence) for sequence in batch))
            for sequence, response in responses:
                request_xmls.append(response.request_xml)
                if response.raw_response:
                    response_xmls.append(response.raw_response)
                for status in response.statuses:
                    if str(status.error_code or "") == "0":
                        if not status.ftw_seq_no:
                            status.ftw_seq_no = str(sequence)
                        statuses.append(status)
                error = response.error or self._status_error(response.statuses, ignore_error_codes={"59"})
                if error:
                    errors.append(error)
                if self._has_fatal_plan_query_error(response.statuses):
                    fatal_plan_error = True
            if fatal_plan_error:
                break

        if fatal_plan_error:
            return statuses, request_xmls, response_xmls, "; ".join(errors) if errors else None

        fallback = await self.ftwilliams.run_query(FTWilliamsQueryRequest(operation="query_schedule_a", send=True, **query_payload_base))
        request_xmls.append(fallback.request_xml)
        if fallback.raw_response:
            response_xmls.append(fallback.raw_response)
        if fallback.success:
            statuses = self._merge_schedule_statuses(statuses, [status for status in fallback.statuses if str(status.error_code or "") == "0"])
        else:
            error = fallback.error or self._status_error(fallback.statuses, ignore_error_codes={"59"})
            if error:
                errors.append(error)
        return statuses, request_xmls, response_xmls, "; ".join(errors) if errors else None

    async def approve_and_update(
        self,
        filing_id: str,
        *,
        reason: str = "",
        send_to_ftw: bool = False,
        refresh_current_before_update: bool = True,
        run_edit_checks: bool = False,
        override_blockers: bool = False,
        selected_field_ids: list[str] | None = None,
        include_broker_updates: bool = False,
    ) -> FTWilliamsReview | None:
        """Approve a filing, always refreshing FT Williams before a live send.

        Accept the legacy refresh flag for caller compatibility.
        """
        if send_to_ftw:
            from app.services.import_outbox import assert_import_not_refreshing
            await assert_import_not_refreshing(get_repository(), filing_id)
            from app.services.field_decisions import FieldDecisionService
            if await FieldDecisionService(get_repository()).pending(filing_id):
                raise ValueError('A field choice is still being verified. Wait before sending.')
        from app.services.automation_validation import assert_filing_mutations_allowed
        await assert_filing_mutations_allowed(filing_id)
        if not send_to_ftw:
            return await self._approve_and_update_unlocked(
                filing_id,
                reason=reason,
                send_to_ftw=False,
                run_edit_checks=run_edit_checks,
                override_blockers=override_blockers,
                selected_field_ids=selected_field_ids,
                include_broker_updates=include_broker_updates,
            )

        repo = get_repository()
        existing_review = await repo.get_ftwilliams_review(filing_id)
        lock_key = self._ftw_update_lock_key(existing_review, filing_id)
        lock = _FTW_UPDATE_LOCKS.setdefault(lock_key, asyncio.Lock())
        async with lock:
            # The fresh vendor snapshot and the replace-style write execute in
            # one critical section so parallel Schedule A uploads cannot
            # overwrite each other's sibling records.
            return await self._approve_and_update_unlocked(
                filing_id,
                reason=reason,
                send_to_ftw=True,
                run_edit_checks=run_edit_checks,
                override_blockers=override_blockers,
                selected_field_ids=selected_field_ids,
                include_broker_updates=include_broker_updates,
            )

    @staticmethod
    def _ftw_update_lock_key(review: FTWilliamsReview | None, filing_id: str) -> tuple[str, ...]:
        if review:
            customer = str(review.ftw_customer_id or review.customer_id or "").strip()
            plan = str(review.ftw_plan_id or review.plan_id or "").strip()
            year = str(review.year or review.comparison_year or "").strip()
            if customer and plan and year:
                return "ftw-plan", customer, plan, year
        return "filing", str(filing_id)

    async def _approve_and_update_unlocked(
        self,
        filing_id: str,
        *,
        reason: str = "",
        send_to_ftw: bool = False,
        run_edit_checks: bool = False,
        override_blockers: bool = False,
        selected_field_ids: list[str] | None = None,
        include_broker_updates: bool = False,
    ) -> FTWilliamsReview | None:
        repo = get_repository()
        published_rules = await FieldRuleService(repo).published_rules()
        if not send_to_ftw:
            fields = [field for field in await repo.list_fields(filing_id) if not is_retired_field(field)]
            review = await repo.get_ftwilliams_review(filing_id)
            approval_fields = fields
            if review and review.schedule_a_contract_type in {
                ScheduleAContractType.EXPERIENCE_RATED,
                ScheduleAContractType.NONEXPERIENCE_RATED,
            }:
                approval_fields = filter_schedule_a_fields_for_contract_type(fields, review.schedule_a_contract_type, rules=published_rules)
            approval_error = self._approval_blocking_error(approval_fields)
            if review and review.current_query_sent and (
                not review.current_year_exists or review.bring_forward_required
            ):
                raise ValueError(
                    "The current-year FT Williams record is missing. Complete FT Williams' native Bring Forward action and refresh FTW data before approval."
                )
            contract_type_error = self._review_contract_type_block_reason(review) if review else None
            if contract_type_error:
                raise ValueError(contract_type_error)
            plan_year_error = self._review_plan_year_block_reason(review) if review else None
            if plan_year_error:
                raise ValueError(plan_year_error)
            validation_error = self._review_validation_blocking_error(
                review,
                fields=approval_fields,
                action="approving this filing",
            ) if review else None
            approval_blockers = "; ".join(
                str(message) for message in (approval_error, validation_error) if message
            ) or None
            if approval_blockers and not override_blockers:
                raise ValueError(approval_blockers)
            await repo.update_filing(
                filing_id,
                {
                    "status": FilingStatus.APPROVED,
                    "approved_at": datetime.utcnow(),
                    "error_message": None,
                },
            )
            await repo.add_event(ReviewEvent(filing_id=filing_id, type="APPROVE", reason=reason))
            await repo.add_audit(
                AuditLog(
                    filing_id=filing_id,
                    event="APPROVED",
                    message="Reviewer approved filing.",
                    details={
                        "reason": reason,
                        "override_blockers": bool(approval_blockers and override_blockers),
                        "approval_blockers": approval_blockers,
                    },
                )
            )
            return await repo.get_ftwilliams_review(filing_id)

        # Rebuild the outbound XML immediately before sending. FT Williams treats
        # Schedule A updates as a full replacement set, so sending stale XML that
        # only contains the selected schedule can remove the other Schedule A rows.
        existing_review = await repo.get_ftwilliams_review(filing_id)
        if existing_review and selected_field_ids is None:
            validation_error = self._review_validation_blocking_error(
                existing_review,
                fields=[
                    field
                    for field in await repo.list_fields(filing_id)
                    if not is_retired_field(field)
                ],
                action="sending to FT Williams",
                include_brokers=bool(existing_review.current_query_success),
            )
            if validation_error:
                raise ValueError(validation_error)
        had_active_failure = bool(
            existing_review
            and (
                existing_review.active_failure
                or (
                    existing_review.failure_dismissed_at is None
                    and existing_review.status in {
                        FTWilliamsReviewStatus.UPDATE_FAILED,
                        FTWilliamsReviewStatus.UPDATE_UNKNOWN,
                    }
                )
            )
        )
        # Live replace-style writes must always use a fresh vendor snapshot.
        # A cached snapshot can omit a Schedule A that was manually added in
        # FT Williams after the cache was populated.
        can_reuse_current_snapshot = False
        reviewed_broker_snapshot = (existing_review.schedule_a_broker_roster.current_snapshot_sha256
            if existing_review and existing_review.schedule_a_broker_roster else None)
        review = await self.prepare_review(
            filing_id,
            send_queries=True,
            reuse_current_snapshot=can_reuse_current_snapshot,
        )
        if (reviewed_broker_snapshot and review.schedule_a_broker_roster
                and review.schedule_a_broker_roster.write_strategy != 'MERGE'
                and (selected_field_ids is None or include_broker_updates)
                and reviewed_broker_snapshot != review.schedule_a_broker_roster.current_snapshot_sha256):
            error_message = "FTWilliam destination or broker data changed after review. Refresh and review the new broker replacement before sending."
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        if not review.configured:
            error_message = "FT Williams endpoint and KeyID must be configured before sending approved updates."
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        if not review.current_query_success or review.current_query_complete is False:
            error_message = review.error_message or "Current FT Williams data must be queried successfully before sending approved updates."
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        if not review.current_year_exists or review.bring_forward_required:
            error_message = (
                "The current-year FT Williams record is missing. Complete FT Williams' native Bring Forward action "
                "and refresh FTW data before sending any update."
            )
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        if review.ftw_editable is False:
            error_message = (
                "FT Williams reports this filing as locked and not editable. "
                "Use Amend Filing in FT Williams, then query current data again before sending."
            )
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        # The review preview intentionally carries complete replacement XML,
        # but approval must send only forms with a real proposed change. This
        # prevents a Form 5500-only edit from rewriting every Schedule A and
        # changing sibling records as a side effect.
        if selected_field_ids is not None:
            try:
                self._prepare_selected_update(review, await repo.list_fields(filing_id), selected_field_ids,
                                              include_broker_updates=include_broker_updates)
            except ValueError as exc:
                await self._record_update_failure(repo, filing_id, review, str(exc))
                raise
            await repo.update_filing(filing_id, {"proposed_xml": combine_ftw_update_xml(review.update_xml_5500, review.update_xml_schedule_a)})
        self._prune_noop_update_payloads(review)
        contract_type_error = self._review_contract_type_block_reason(review) if selected_field_ids is None or review.update_xml_schedule_a else None
        if contract_type_error:
            await self._record_update_failure(repo, filing_id, review, contract_type_error)
            raise ValueError(contract_type_error)
        selected_date_update = any(field.update_included and "plan_year" in str(field.rule_key) for field in review.fields)
        plan_year_error = self._review_plan_year_block_reason(review) if selected_field_ids is None or selected_date_update else None
        if plan_year_error:
            await self._record_update_failure(repo, filing_id, review, plan_year_error)
            raise ValueError(plan_year_error)
        validation_error = self._review_validation_blocking_error(review, action="sending to FT Williams",
            selected_field_ids=selected_field_ids, include_brokers=selected_field_ids is None or include_broker_updates)
        if validation_error:
            await self._record_update_failure(repo, filing_id, review, validation_error)
            raise ValueError(validation_error)
        schedule_a_required_error = self._missing_required_schedule_a_payload(review)
        if schedule_a_required_error:
            await self._record_update_failure(repo, filing_id, review, schedule_a_required_error)
            raise ValueError(schedule_a_required_error)
        if self._can_finalize_reconciled_noop(review, had_active_failure=had_active_failure):
            return await self._record_reconciled_noop_success(
                repo,
                filing_id,
                review,
                reason=reason,
                manual_selection=selected_field_ids is not None,
            )
        if (
            review.update_xml_schedule_a
            and "DOLScheduleAData" in review.update_xml_schedule_a
            and not get_settings().ftwlink_schedule_a_updates_enabled
        ):
            error_message = (
                "Schedule A sending is temporarily disabled because the FT Williams sandbox returned an "
                "empty response and removed existing Schedule A records during verified replace-style tests. "
                "Restore the records in FT Williams and confirm the vendor update contract before enabling sends."
            )
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)
        schedule_a_safety_error = self._missing_schedule_a_records_for_safe_send(review,
            check_brokers=selected_field_ids is None or include_broker_updates)
        if schedule_a_safety_error:
            await self._record_update_failure(repo, filing_id, review, schedule_a_safety_error)
            raise ValueError(schedule_a_safety_error)
        if not any(
            [
                bool(review.update_xml_5500 and "DOL5500Data" in review.update_xml_5500),
                bool(review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a),
            ]
        ):
            error_message = "No FT Williams changes remain to send for the currently queried forms."
            await self._record_update_failure(repo, filing_id, review, error_message)
            raise ValueError(error_message)

        settings = get_settings()
        review.query_access_verified = bool(
            review.current_query_success and review.current_query_complete is not False
        )
        review.schema_validation_results = []
        review.schema_validation_blocked = False
        if settings.ftw_schema_validation_enabled:
            validation_mode = "ENFORCE" if settings.ftw_schema_enforcement_enabled else "OBSERVE"
            schema_service = FTWilliamsSchemaService()
            if review.update_xml_5500 and "DOL5500Data" in review.update_xml_5500:
                review.schema_validation_results.append(
                    schema_service.validate_outgoing_xml(
                        FormType.FORM_5500,
                        review.year or review.comparison_year or "",
                        review.update_xml_5500,
                        mode=validation_mode,
                    )
                )
            if review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a:
                trusted_preserved_values = self._trusted_schedule_a_preserved_values(review)
                review.schema_validation_results.append(
                    schema_service.validate_outgoing_xml(
                        FormType.SCHEDULE_A,
                        review.year or review.comparison_year or "",
                        review.update_xml_schedule_a,
                        mode=validation_mode,
                        trusted_preserved_values=trusted_preserved_values,
                    )
                )
            schema_issues = [
                issue
                for result in review.schema_validation_results
                for issue in result.issues
            ]
            if schema_issues and settings.ftw_schema_enforcement_enabled:
                review.schema_validation_blocked = True
                details = "; ".join(
                    f"{issue.tag}:{issue.value} ({issue.reason}; expected {issue.expected_format or 'documented FT format'})"
                    for issue in schema_issues
                )
                error_message = f"FT Williams schema validation blocked the update: {details}"
                await self._record_update_failure(repo, filing_id, review, error_message)
                raise ValueError(error_message)

        effective_edit_checks = bool(run_edit_checks or settings.ftw_auto_edit_checks_enabled)
        if effective_edit_checks:
            baseline = await self.ftwilliams.run_query(
                FTWilliamsQueryRequest(
                    operation="edit_checks_5500",
                    ftw_customer_id=review.ftw_customer_id,
                    ftw_plan_id=review.ftw_plan_id,
                    year=review.year,
                    send=True,
                )
            )
            review.edit_check_baseline_request_xml = baseline.request_xml
            review.edit_check_baseline_response_xml = baseline.raw_response or baseline.error
            review.edit_check_baseline_success = baseline.success
            review.edit_check_baseline_issues = self.ftwilliams.parse_edit_check_issues(
                baseline.statuses or []
            )
            review.update_diagnostics = self._operation_diagnostics([baseline])

        preserved_validation_results = list(review.schema_validation_results)
        preserved_baseline = {
            "request": review.edit_check_baseline_request_xml,
            "response": review.edit_check_baseline_response_xml,
            "success": review.edit_check_baseline_success,
            "issues": list(review.edit_check_baseline_issues or []),
        }
        sent_form_5500 = bool(review.update_xml_5500 and "DOL5500Data" in review.update_xml_5500)
        sent_schedule_a = bool(review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a)
        created_schedule_a = bool(
            sent_schedule_a
            and review.schedule_a_match
            and review.schedule_a_match.get("create_new")
        )

        response_parts: list[str] = []
        retry_count = 0
        success = False
        ftw_accepted = False
        error_message: str | None = None
        verification_attempted = False
        verification_success: bool | None = None
        verification_mismatches: list[dict] = []
        verification_request_xml: str | None = None
        verification_response_xml: str | None = None
        verification_observations: list[dict] = []
        schedule_a_snapshot_xml = self._build_schedule_a_restore_xml(review)
        recovery_responses: list = []
        schedule_a_restore = {
            "attempted": False,
            "success": None,
            "response_xml": None,
            "verification_request_xml": None,
            "verification_response_xml": None,
            "verification_mismatches": [],
        }
        review.update_readback_observations = []
        responses = await self._send_update_payload(review)
        sent_form_types = {
            FormType.FORM_5500
            for response in responses
            if response.operation == "update_5500"
        } | {
            FormType.SCHEDULE_A
            for response in responses
            if response.operation == "update_schedule_a"
        }
        wire_documents = {FormType.FORM_5500: self._update_documents(review.update_xml_5500, 'DOL5500Data')}
        schedule_documents = self._schedule_update_documents_with_sequences(review)
        wire_documents[FormType.SCHEDULE_A] = [document for document in schedule_documents
            if str(document.get('__ftw_seq_no') or '') == str(review.ftw_seq_no or '')]
        attempted_fields = {
            self._comparison_field_key(field): {
                "field_id": field.field_id,
                "tag": field.ftw_tag,
                "label": field.label,
                "form_type": field.form_type.value if field.form_type else None,
                "source_value": field.proposed_value,
                "wire_source_context_sha256": review.source_context_sha256,
                "wire_target": {key: str(getattr(review, key) or '') for key in
                                ('ftw_customer_id', 'ftw_plan_id', 'year', 'ftw_seq_no')},
                "sent_value": (wire_documents.get(field.form_type) or [{}])[0].get(field.ftw_tag, field.proposed_value)
                    if len(wire_documents.get(field.form_type) or []) == 1 else field.proposed_value,
            }
            for field in review.fields
            if field.changed and field.update_included and field.form_type in sent_form_types
        }
        attempted_field_keys = set(attempted_fields)
        attempted_count = len(attempted_field_keys)
        response_parts.extend(
            response.raw_response or response.error or ""
            for response in responses
            if response.raw_response or response.error
        )
        ftw_accepted = bool(responses) and all(response.success for response in responses)
        review.update_access_status = "GRANTED" if ftw_accepted else "DENIED"
        error_message = None if ftw_accepted else "; ".join(
            filter(None, [response.error or self._status_error(response.statuses) for response in responses])
        )

        verification = None
        if any(self._update_response_is_ambiguous(response) for response in responses):
            # A malformed Schedule A response does not say whether FT Williams
            # saved the replacement, preserved the original, or lost records.
            if any(response.operation == "update_schedule_a" for response in responses):
                clear_ftw_current_snapshot_cache()
                verification = await self._verify_update_readback(review)
            if not verification or not verification["success"]:
                if (
                    verification
                    and schedule_a_snapshot_xml
                    and self._schedule_a_verification_confirms_corruption(verification["mismatches"])
                ):
                    schedule_a_restore = await self._restore_schedule_a_snapshot(review, schedule_a_snapshot_xml)
                    recovery_responses.extend(schedule_a_restore.get("responses") or [])
                return await self._record_ambiguous_update(
                    repo,
                    filing_id,
                    review,
                    attempted_fields,
                    attempted_field_keys,
                    responses,
                    verification=verification,
                    schedule_a_restore=schedule_a_restore,
                    recovery_responses=recovery_responses,
                    manual_selection=selected_field_ids is not None,
                )

        mixed_schedule_response = next(
            (
                response
                for response in responses
                if response.operation == "update_schedule_a"
                and self._update_response_is_mixed(response)
            ),
            None,
        )
        if mixed_schedule_response is not None and verification is None:
            vendor_error = self._status_error(mixed_schedule_response.statuses)
            error_message = "FT Williams partially accepted the Schedule A replacement set" + (
                f": {vendor_error}" if vendor_error else "."
            )
            if schedule_a_snapshot_xml:
                schedule_a_restore = await self._restore_schedule_a_snapshot(review, schedule_a_snapshot_xml)
                recovery_responses.extend(schedule_a_restore.get("responses") or [])
                if schedule_a_restore["success"]:
                    error_message += " The original Schedule A records were automatically restored and verified."
                else:
                    error_message += (
                        " Automatic restoration could not be verified; manual FT Williams recovery is required."
                    )
            else:
                error_message += " No complete pre-update snapshot was available; manual FT Williams recovery is required."

        if ftw_accepted or verification:
            if verification is None:
                clear_ftw_current_snapshot_cache()
                verification = await self._verify_update_readback(review)
            verification_attempted = True
            verification_success = bool(verification["success"])
            verification_mismatches = verification["mismatches"]
            verification_request_xml = verification["request_xml"]
            verification_response_xml = verification["response_xml"]
            verification_observations = deepcopy(verification.get("observations") or [])
            if verification_success:
                success = True
                error_message = None
            else:
                mismatch_fields = ", ".join(
                    str(item.get("tag") or item.get("form") or "field")
                    for item in verification_mismatches[:8]
                )
                error_message = (
                    "FT Williams accepted the update, but read-back verification did not match the sent values"
                    f" ({mismatch_fields or 'updated fields'})."
                )
                schedule_a_corruption_confirmed = self._schedule_a_verification_confirms_corruption(
                    verification_mismatches
                )
                if schedule_a_corruption_confirmed and schedule_a_snapshot_xml:
                    schedule_a_restore = await self._restore_schedule_a_snapshot(review, schedule_a_snapshot_xml)
                    recovery_responses.extend(schedule_a_restore.get("responses") or [])
                    if schedule_a_restore["success"]:
                        error_message += " The original Schedule A records were automatically restored and verified."
                    else:
                        error_message += (
                            " Automatic restoration could not be verified; manual FT Williams recovery is required."
                        )
                elif any(
                    str(item.get("form") or "") == "DOLScheduleAData"
                    for item in verification_mismatches
                ):
                    error_message += (
                        " The Schedule A record set is still present, so no destructive full-record rollback was attempted."
                    )

        clear_ftw_current_snapshot_cache()
        reconciliation_context={}
        source_filing=await repo.get_validation_filing(filing_id) if sent_schedule_a and verification_success is True else None
        if source_filing and source_filing.schedule_a_source_group:
            # Only this request's successful literal readback can establish a
            # newly created group's sequence before its receipt is persisted.
            selected_sequence=str((review.schedule_a_match or {}).get('ftw_seq_no') or '')
            own_sequences={str(observation.get('actual_sequence') or '') for observation in verification_observations
                if observation.get('form_type')==FormType.SCHEDULE_A.value
                and str(observation.get('expected_sequence') or '')==('' if created_schedule_a else selected_sequence)
                and observation.get('actual_sequence')}
            if len(own_sequences)==1:reconciliation_context['verified_group_target']=own_sequences.pop()
        reconciled = await self.prepare_review(filing_id, send_queries=True,**reconciliation_context)
        broker_update_verified = verification_success is True and await self._acknowledge_verified_broker_review(
            filing_id, review, reconciled, verification_observations,
            broker_updates_selected=selected_field_ids is None or include_broker_updates,
        )
        if broker_update_verified:
            # Advance only to the snapshot proved by this successful write.
            reconciled = await self.prepare_review(filing_id, send_queries=False)
        if verification_success is True:
            # Only this attempt's complete literal readback may acknowledge a
            # shorter authorized wire value before its receipt is persisted.
            wire_proof = review.model_copy(update={
                'update_results': list(attempted_fields.values()),
                'update_verification_attempted': True, 'update_verification_success': True,
                'update_verification_mismatches': [],
                'update_readback_observations': verification_observations})
            if created_schedule_a and any(o.get('form_type') == FormType.SCHEDULE_A.value
                    and not o.get('expected_sequence')
                    and str(o.get('actual_sequence')) == str(reconciled.ftw_seq_no)
                    for o in verification_observations):
                wire_proof.ftw_seq_no = reconciled.ftw_seq_no
            self._apply_verified_wire_equivalence(reconciled, wire_proof)
            for key, value in self._review_decision_count_updates(reconciled).items():
                setattr(reconciled, key, value)
        remaining_field_keys = self._remaining_attempted_keys(attempted_field_keys, reconciled)
        remaining_count = len(remaining_field_keys)
        confirmed_count = max(0, attempted_count - remaining_count)
        if self._reconciled_update_is_safe(
            attempted_count=attempted_count,
            remaining_count=remaining_count,
            current_query_success=reconciled.current_query_success,
            verification_attempted=verification_attempted,
            verification_mismatches=verification_mismatches,
        ):
            success = True
            error_message = None
            verification_attempted = True
            verification_success = True
            verification_mismatches = []

        review = reconciled
        review.schema_validation_results = preserved_validation_results
        review.schema_validation_blocked = False
        review.query_access_verified = bool(
            review.current_query_success and review.current_query_complete is not False
        )
        review.update_access_status = "GRANTED" if ftw_accepted or verification_success else "DENIED"
        review.edit_check_baseline_request_xml = preserved_baseline["request"]
        review.edit_check_baseline_response_xml = preserved_baseline["response"]
        review.edit_check_baseline_success = preserved_baseline["success"]
        review.edit_check_baseline_issues = preserved_baseline["issues"]
        review.edit_check_final_success = None
        review.edit_check_final_issues = []
        review.edit_check_validation_status = "NOT_RUN"
        review.edit_check_new_issues = []
        review.edit_check_resolved_issues = []
        review.update_response_xml = "\n\n".join(response_parts) or None
        review.update_verification_attempted = verification_attempted
        review.update_verification_success = verification_success
        review.update_verification_mismatches = verification_mismatches
        review.update_verification_request_xml = verification_request_xml
        review.update_verification_response_xml = verification_response_xml
        # prepare_review returns a newly persisted review. Carry this attempt's
        # literal vendor observations across that refresh, not a prior receipt's
        # observations (or an empty pre-send snapshot).
        review.update_readback_observations = verification_observations
        review.schedule_a_restore_attempted = bool(schedule_a_restore["attempted"])
        review.schedule_a_restore_success = schedule_a_restore["success"]
        review.schedule_a_restore_response_xml = schedule_a_restore["response_xml"]
        review.schedule_a_restore_verification_request_xml = schedule_a_restore["verification_request_xml"]
        review.schedule_a_restore_verification_response_xml = schedule_a_restore["verification_response_xml"]
        review.schedule_a_restore_verification_mismatches = list(
            schedule_a_restore["verification_mismatches"] or []
        )
        review.update_attempted_count = attempted_count
        review.update_confirmed_count = confirmed_count
        review.update_remaining_count = remaining_count
        mismatches_by_tag = {
            str(item.get("tag") or ""): item
            for item in verification_mismatches
            if item.get("tag")
        }
        review.update_results = [
            {
                **attempted_fields[key],
                "status": "NEEDS_CORRECTION" if key in remaining_field_keys else "VERIFIED",
                "returned_value": self.literal_readback_value(review, attempted_fields[key]),
                "returned_value_source": "VENDOR_READBACK" if self.literal_readback_value(review, attempted_fields[key]) is not None else "NOT_RETURNED",
                "comparison_rule": "TAG_AWARE_COMPARISON",
                "reason": (
                    mismatches_by_tag.get(str(attempted_fields[key].get("tag") or ""), {}).get("reason")
                    or ("FT Williams still returns a different value." if key in remaining_field_keys else "Confirmed by FT Williams read-back.")
                ),
            }
            for key in attempted_field_keys
            if key in attempted_fields
        ]
        review.update_retry_count = retry_count
        review.update_diagnostics = self._operation_diagnostics([*responses, *recovery_responses])
        verified_update = bool(
            success
            and (attempted_count > 0 or broker_update_verified)
            and remaining_count == 0
            and verification_attempted
            and verification_success is True
        )
        review.update_receipt = (
            self._build_update_receipt(
                review,
                sent_form_5500=sent_form_5500,
                sent_schedule_a=sent_schedule_a,
                created_schedule_a=created_schedule_a,
            )
            if verified_update
            else None
        )

        if verified_update and effective_edit_checks:
            edit_checks = await self.ftwilliams.run_query(
                FTWilliamsQueryRequest(
                    operation="edit_checks_5500",
                    ftw_customer_id=review.ftw_customer_id,
                    ftw_plan_id=review.ftw_plan_id,
                    year=review.year,
                    send=True,
                )
            )
            review.edit_check_request_xml = edit_checks.request_xml
            review.edit_check_response_xml = edit_checks.raw_response or edit_checks.error
            review.edit_check_final_success = edit_checks.success
            review.edit_check_final_issues = self.ftwilliams.parse_edit_check_issues(
                edit_checks.statuses or []
            )
            review.update_diagnostics.extend(self._operation_diagnostics([edit_checks]))
            self._classify_edit_check_result(review)

        if verified_update and settings.ftw_pdf_audit_enabled:
            review.audit_pdf_status = "GENERATING"
            try:
                pdf_response, pdf_bytes = await self.ftwilliams.generate_dol_document(
                    ftw_customer_id=review.ftw_customer_id or "",
                    ftw_plan_id=review.ftw_plan_id or "",
                    year=review.year or review.comparison_year or "",
                    document="A",
                    ftw_seq_no=review.ftw_seq_no,
                )
                if not pdf_response.success or not pdf_bytes:
                    raise ValueError(
                        pdf_response.error
                        or self._status_error(pdf_response.statuses)
                        or "FT Williams did not return a valid Schedule A PDF."
                    )
                stored_pdf = StorageService().save_pdf(
                    f"{filing_id}-ftw-schedule-a-{review.year or review.comparison_year or 'current'}.pdf",
                    "application/pdf",
                    pdf_bytes,
                )
                review.audit_pdf_status = "AVAILABLE"
                review.audit_pdf_key = stored_pdf.get("key")
                review.audit_pdf_bucket = stored_pdf.get("bucket")
                review.audit_pdf_local_path = stored_pdf.get("local_path")
                review.audit_pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
                review.audit_pdf_created_at = datetime.utcnow()
                review.audit_pdf_error = None
            except Exception as exc:  # Evidence failure must not turn a verified write into a failed write.
                review.audit_pdf_status = "FAILED"
                review.audit_pdf_error = str(exc)

        review.error_message = error_message
        review.status = FTWilliamsReviewStatus.UPDATE_SENT if success else FTWilliamsReviewStatus.UPDATE_FAILED
        review.client_error = self._normalize_review_error(review.error_message, review.fields)
        if success:
            review.active_failure = False
            review.active_failure_reason = None
            review.active_failure_client_error = None
            review.active_failure_type = None
            review.active_failure_issue_count = None
            review.active_failure_issue_groups = []
            review.active_failure_at = None
            review.failure_dismissed_at = None
            review.failure_dismissed_reason = None
        else:
            self._activate_failure(review, error_message or "FT Williams update failed.")

        remaining_work = bool(unresolved_ordinary_fields(review) or review.broker_updates_pending
            or schedule_prerequisites(review)
            or (review.plan_year_conflict and not review.plan_year_resolution)
            or any(f.decision == FTWFieldDecision.WILL_UPDATE and f.changed for f in review.fields))
        review.update_progress = ('PARTIAL' if remaining_work else 'COMPLETE') if success else 'PENDING'
        await repo.upsert_ftwilliams_review(review)
        await repo.update_filing(
            filing_id,
            {
                "status": (FilingStatus.NEEDS_REVIEW if selected_field_ids is not None else FilingStatus.APPROVED) if success else FilingStatus.FAILED,
                **({} if selected_field_ids is not None else {"approved_at": datetime.utcnow() if success else None}),
                "error_message": review.error_message,
                **self.verified_outcome_summary(review),
            },
        )
        await repo.add_event(ReviewEvent(filing_id=filing_id, type="FTW_UPDATE" if selected_field_ids is not None else "APPROVE_AND_FTW_UPDATE", reason=reason))
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_SENT" if success else "FTWILLIAMS_UPDATE_FAILED",
                message="Selected fields were sent to FT Williams." if success else "FT Williams update failed.",
                details={
                    "error": review.error_message,
                    "run_edit_checks": effective_edit_checks,
                    "updated_field_count": confirmed_count,
                    "ftw_accepted": ftw_accepted,
                    "update_attempted_count": attempted_count,
                    "update_confirmed_count": confirmed_count,
                    "update_remaining_count": remaining_count,
                    "update_retry_count": retry_count,
                    "verification_attempted": review.update_verification_attempted,
                    "verification_success": review.update_verification_success,
                    "verification_mismatch_count": len(review.update_verification_mismatches),
                    "schedule_a_restore_attempted": review.schedule_a_restore_attempted,
                    "schedule_a_restore_success": review.schedule_a_restore_success,
                    "schedule_a_restore_mismatch_count": len(review.schedule_a_restore_verification_mismatches),
                    "error_code": review.active_failure_client_error.code if review.active_failure_client_error else None,
                    "operation_diagnostics": [item.model_dump(mode="json") for item in review.update_diagnostics],
                    "schema_validation": [item.model_dump(mode="json") for item in review.schema_validation_results],
                    "query_access_verified": review.query_access_verified,
                    "update_access_status": review.update_access_status,
                    "edit_check_baseline_success": review.edit_check_baseline_success,
                    "edit_check_final_success": review.edit_check_final_success,
                    "edit_check_validation_status": review.edit_check_validation_status,
                    "edit_check_new_issue_count": len(review.edit_check_new_issues),
                    "edit_check_resolved_issue_count": len(review.edit_check_resolved_issues),
                    "audit_pdf_status": review.audit_pdf_status,
                    "audit_pdf_sha256": review.audit_pdf_sha256,
                    "update_receipt": (
                        review.update_receipt.model_dump(mode="json")
                        if review.update_receipt
                        else None
                    ),
                },
            )
        )
        if success and had_active_failure:
            await repo.add_audit(
                AuditLog(
                    filing_id=filing_id,
                    event="FTWILLIAMS_UPDATE_FAILURE_RESOLVED",
                    message="Previous FT Williams update failure was resolved by a verified successful update.",
                    details={"updated_field_count": confirmed_count},
                )
            )
        return review

    async def _send_update_payload(self, review: FTWilliamsReview) -> list:
        from app.services.automation_validation import assert_filing_mutations_allowed
        await assert_filing_mutations_allowed(review.filing_id)
        from app.services.ftw_qa_guard import configure_qa_write_guard
        await configure_qa_write_guard(review,self.ftwilliams)
        responses = []
        async def dispatch(operation: str, xml: str):
            from app.services.import_outbox import assert_import_not_refreshing
            await assert_import_not_refreshing(get_repository(), review.filing_id)
            from app.services.field_decisions import FieldDecisionService
            if await FieldDecisionService(get_repository()).pending(review.filing_id):
                raise ValueError('A field choice is still being verified. Wait before sending.')
            from app.services.shared_worksheet_decisions import SharedWorksheetDecisions
            await SharedWorksheetDecisions(get_repository()).assert_current(review, operation)
            # Persist the *selected* request at the dispatch boundary, not the
            # subsequently regenerated whole-review preview. Fail before any
            # vendor write if durable intent evidence cannot be recorded.
            masked = re.sub(r'(<(?:[\w.-]+:)?KeyID\b[^>]*>).*?(</(?:[\w.-]+:)?KeyID\s*>)',
                r'\1[REDACTED]\2', xml, flags=re.I | re.S)
            await get_repository().add_audit(AuditLog(
                filing_id=review.filing_id, event="FTWILLIAMS_DISPATCH_INTENT",
                message="Selected FT Williams request recorded before dispatch.",
                details={"operation": operation, "xml": masked,
                    "masked_xml_sha256": hashlib.sha256(masked.encode()).hexdigest(),
                    "target": {"customer": review.ftw_customer_id, "plan": review.ftw_plan_id,
                               "year": review.year, "sequence": review.ftw_seq_no},
                    "selected_field_ids": [f.field_id for f in review.fields if f.changed and f.update_included
                        and f.form_type == (FormType.FORM_5500 if operation == "update_5500" else FormType.SCHEDULE_A)]}))
            from app.services.ftw_send_operations import active_send_operation
            journal = active_send_operation.get()
            if journal:
                await journal(review, operation)
            return await self.ftwilliams.send_xml(operation, xml)
        if review.update_xml_5500 and "DOL5500Data" in review.update_xml_5500:
            form_response = await dispatch("update_5500", review.update_xml_5500)
            responses.append(form_response)
            if not form_response.success or self._update_response_is_ambiguous(form_response):
                return responses
        if review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a:
            responses.append(await dispatch("update_schedule_a", review.update_xml_schedule_a))
        return responses

    @staticmethod
    def literal_readback_value(review: FTWilliamsReview, result: dict) -> str | None:
        def same_schedule(observation):
            sequence = str(review.ftw_seq_no or '')
            expected = str(observation.get('expected_sequence') or '')
            actual = str(observation.get('actual_sequence') or '')
            # A newly created record has no expected sequence in the sent
            # payload. Bind its durable observation to the assigned record.
            # A contradictory expected/actual pair never supplies evidence.
            return bool(sequence and (
                (expected == sequence and (not actual or actual == sequence))
                or (not expected and actual == sequence)))
        observations = [o for o in review.update_readback_observations
            if o.get("form_type") == result.get("form_type")
            and (result.get("form_type") != FormType.SCHEDULE_A.value
                 or same_schedule(o))]
        if len(observations) != 1:
            return None
        return observations[0].get("values", {}).get(result.get("tag"))

    @classmethod
    def with_literal_readback_results(cls, review: FTWilliamsReview) -> FTWilliamsReview:
        """Project legacy missing result values from durable verified evidence.

        This is a read-only response projection: receipts, source choices and
        stored update outcomes are neither rewritten nor sent again.
        """
        if (not review.update_receipt or not review.update_verification_attempted
                or review.update_verification_success is not True):
            return review
        receipt = review.update_receipt
        if (not review.year or receipt.year != review.year
                or (receipt.ftw_plan_url and review.ftw_plan_url and receipt.ftw_plan_url != review.ftw_plan_url)):
            return review
        projected = review.model_copy(update={'update_results':deepcopy(review.update_results)})
        for result in projected.update_results:
            if result.get('status') != 'VERIFIED' or result.get('returned_value') is not None:
                continue
            if (result.get('form_type') == FormType.SCHEDULE_A.value
                    and (not receipt.ftw_seq_no or receipt.ftw_seq_no != review.ftw_seq_no)):
                continue
            value = cls.literal_readback_value(review, result)
            if value is not None:
                result.update(returned_value=value, returned_value_source='VENDOR_READBACK')
        return projected

    @staticmethod
    def verified_outcome_summary(review: FTWilliamsReview) -> dict:
        valid = (review.status == FTWilliamsReviewStatus.UPDATE_SENT
            and not review.broker_updates_pending
            and review.update_verification_attempted and review.update_verification_success is True
            and review.update_remaining_count == 0 and review.update_receipt is not None)
        receipt = review.update_receipt if valid else None
        return {"verified_update_count": review.update_confirmed_count if valid else None,
            "verified_update_at": receipt.verified_at if receipt else None,
            "verified_update_action": receipt.action if receipt else None,
            "verified_receipt_id": receipt.receipt_id if receipt else None}

    def _build_schedule_a_restore_xml(self, review: FTWilliamsReview) -> str:
        """Build the exact pre-write Schedule A set for emergency restoration."""
        if not review.update_xml_schedule_a or "DOLScheduleAData" not in review.update_xml_schedule_a:
            return ""
        records = list(review.schedule_a_records or [])
        if not records:
            return ""
        identity = self._current_query_identity_from_review(review)
        restore_xml = build_schedule_a_records_update_xml(
            records,
            None,
            [],
            transaction_type="2",
            **{key: value for key, value in identity.items() if key != "ftw_seq_no"},
        )
        if schedule_a_replacement_data_gaps(records, restore_xml, require_exact_payment_controls=True):
            return ""
        return restore_xml

    async def _restore_schedule_a_snapshot(self, review: FTWilliamsReview, restore_xml: str) -> dict:
        """Restore and verify the pre-write Schedule A set after an unsafe result."""
        result = {
            "attempted": True,
            "success": False,
            "response_xml": None,
            "verification_request_xml": None,
            "verification_response_xml": None,
            "verification_mismatches": [],
            "responses": [],
        }
        response = await self.ftwilliams.send_xml("update_schedule_a", restore_xml)
        result["responses"] = [response]
        result["response_xml"] = response.raw_response or response.error
        if not response.success and not self._update_response_is_ambiguous(response):
            result["verification_mismatches"] = [
                {
                    "form": "DOLScheduleAData",
                    "tag": "DOLScheduleAData",
                    "reason": response.error
                    or self._status_error(response.statuses)
                    or "FT Williams did not confirm the restoration request.",
                }
            ]
            return result

        clear_ftw_current_snapshot_cache()
        restore_review = review.model_copy(deep=True)
        restore_review.update_xml_5500 = None
        restore_review.update_xml_schedule_a = restore_xml
        verification = await self._verify_update_readback(restore_review)
        result["success"] = bool(verification["success"])
        result["verification_request_xml"] = verification["request_xml"]
        result["verification_response_xml"] = verification["response_xml"]
        result["verification_mismatches"] = list(verification["mismatches"] or [])
        return result

    @staticmethod
    def _update_response_is_ambiguous(response) -> bool:
        if not response.sent or response.http_status is None or not 200 <= response.http_status < 300:
            return False
        raw_response = str(response.raw_response or "").strip()
        parse_failed = any(str(status.error_code or "") == "PARSE_ERROR" for status in response.statuses or [])
        return not raw_response or parse_failed

    @staticmethod
    def _update_response_is_mixed(response) -> bool:
        """True when FT Williams accepted some records and rejected others."""
        status_codes = {
            str(status.error_code or "").strip()
            for status in response.statuses or []
            if str(status.error_code or "").strip()
        }
        return "0" in status_codes and any(code != "0" for code in status_codes)

    @staticmethod
    def _comparison_field_key(field: FTWilliamsComparisonField) -> str:
        return str(
            field.field_id
            or field.rule_key
            or f"{field.form_type}:{field.ftw_tag}:{field.label}"
        )

    def _changed_field_keys(self, review: FTWilliamsReview) -> set[str]:
        return {
            self._comparison_field_key(field)
            for field in review.fields
            if field.changed and field.update_included
        }

    def _remaining_attempted_count(self, attempted_keys: set[str], review: FTWilliamsReview) -> int:
        return len(self._remaining_attempted_keys(attempted_keys, review))

    def _remaining_attempted_keys(self, attempted_keys: set[str], review: FTWilliamsReview) -> set[str]:
        refreshed_by_key = {
            self._comparison_field_key(field): field
            for field in review.fields
        }
        return {
            key
            for key in attempted_keys
            if key not in refreshed_by_key or refreshed_by_key[key].changed
        }

    @staticmethod
    def _reconciled_update_is_safe(
        *,
        attempted_count: int,
        remaining_count: int,
        current_query_success: bool,
        verification_attempted: bool,
        verification_mismatches: list[dict],
    ) -> bool:
        """Allow reconciliation recovery only when no read-back safety check failed.

        A fresh comparison can confirm that the target fields changed, but it
        cannot prove that preserved Schedule A records or broker rows remained
        unchanged.  Once the full read-back verifier finds a mismatch, that
        failure must remain visible instead of being overwritten by the target-
        field comparison.
        """
        return bool(
            attempted_count
            and remaining_count == 0
            and current_query_success
            and not verification_attempted
            and not verification_mismatches
        )

    def _verified_shortened_wire_value(self, proof: FTWilliamsReview, result: dict) -> str | None:
        """Recognize only a successful, literal readback of allowed shortening."""
        if (not proof.update_verification_attempted or proof.update_verification_success is not True
                or proof.update_verification_mismatches or proof.active_failure):
            return None
        if result.get('wire_source_context_sha256', proof.source_context_sha256) != proof.source_context_sha256:
            return None
        target = result.get('wire_target')
        if target is None:
            # Legacy outcomes recorded the original source as sent_value.
            # Bind their literal proof to its actual query identities before
            # acknowledging an authorized representation, never a new target.
            target = {}
            for attribute, tag in [('ftw_customer_id','FTWCustomerID'),('ftw_plan_id','FTWPlanID'),('year','Year')]:
                values = set(re.findall(r'<'+tag+r'>([^<]+)</'+tag+r'>',proof.update_verification_request_xml or ''))
                if len(values) != 1:
                    return None
                target[attribute] = values.pop().strip()
        if any(not target.get(key) or str(target[key]) != str(getattr(proof,key) or '')
               for key in ('ftw_customer_id','ftw_plan_id','year')):
            return None
        sequence = str(target.get('ftw_seq_no') or '')
        if (result.get('form_type') == FormType.SCHEDULE_A.value and sequence
                and sequence != str(proof.ftw_seq_no or '')):
            return None
        source = result.get('source_value', result.get('sent_value'))
        try:
            normalized = normalize_ftw_update_value(FormType(result.get('form_type')), result.get('tag'), source,
                                                    uppercase_text=True)
        except (ValueError, TypeError, FTWPayloadValidationError):
            return None
        if (len(normalized) >= len(re.sub(r'\s+', ' ', str(source or '')).strip())
                or not values_meaningfully_different(source, normalized, tag=result.get('tag'))):
            return None
        wire = result.get('sent_value') if 'source_value' in result else normalized
        literal = self.literal_readback_value(proof, result)
        if (wire != normalized or literal is None
                or not self._readback_values_equal(wire, literal, tag=result.get('tag'))):
            return None
        return wire

    def _apply_verified_wire_equivalence(self, current: FTWilliamsReview,
                                         proof: FTWilliamsReview | None) -> set[str]:
        if (not proof or not current.source_context_sha256
                or current.source_context_sha256 != proof.source_context_sha256
                or any(str(getattr(current,k) or '') != str(getattr(proof,k) or '')
                       for k in ('ftw_customer_id','ftw_plan_id','year','ftw_seq_no'))):
            return set()
        acknowledged = set()
        results = {str(r.get('field_id')):r for r in proof.update_results if r.get('field_id')}
        source_key = lambda v: re.sub(r'\s+', ' ', str(v or '')).strip().casefold()
        for field in current.fields:
            result = results.get(str(field.field_id))
            if (not result or result.get('tag') != field.ftw_tag or field.validation_blocking
                    or field.decision == FTWFieldDecision.KEEP_CURRENT
                    or result.get('form_type') != (field.form_type.value if field.form_type else None)
                    or source_key(field.proposed_value) != source_key(result.get('source_value',result.get('sent_value')))):
                continue
            wire = self._verified_shortened_wire_value(proof, result)
            if wire is None or values_meaningfully_different(field.current_value,wire,tag=field.ftw_tag):
                continue
            field.changed, field.update_included = False, False
            field.decision = FTWFieldDecision.NO_CHANGE
            field.decision_reason = 'FT Williams matches the verified shortened value from this source.'
            field.update_exclusion_reason = field.decision_reason
            acknowledged.add(field.field_id)
        return acknowledged

    def _reconcile_preserved_update_outcome(
        self,
        existing_review: FTWilliamsReview | None,
        refreshed_fields: list[FTWilliamsComparisonField],
        *,
        current_query_success: bool,
    ) -> dict | None:
        """Keep the last per-field send result visible and refresh it from current FTW values."""
        if not existing_review:
            return None
        if not existing_review.update_results:
            if (existing_review.broker_update_verified and existing_review.update_receipt
                    and existing_review.update_verification_success is True):
                return {'attempted_count':0,'confirmed_count':0,'remaining_count':0,'results':[],
                    'verification_attempted':True,'verification_success':True}
            return None

        results = [dict(result) for result in existing_review.update_results]
        for result in results:
            # Freeze a legacy outcome's original source binding even when a
            # subsequent refresh prepares a review from different source bytes.
            result.setdefault('wire_source_context_sha256', existing_review.source_context_sha256)
        fields_by_id = {
            str(field.field_id): field
            for field in refreshed_fields
            if field.field_id
        }
        if current_query_success:
            for result in results:
                field = fields_by_id.get(str(result.get("field_id") or ""))
                if field is None:
                    field = next(
                        (
                            candidate
                            for candidate in refreshed_fields
                            if candidate.ftw_tag == result.get("tag")
                            and candidate.label == result.get("label")
                            and (
                                not result.get("form_type")
                                or not candidate.form_type
                                or candidate.form_type.value == result.get("form_type")
                            )
                        ),
                        None,
                    )
                if field is None:
                    continue
                wire = self._verified_shortened_wire_value(existing_review, result)
                if wire is not None:
                    result.setdefault('source_value', result.get('sent_value'))
                    result['sent_value'] = wire
                # The sponsor-address row represents several wire fields.
                # Its refreshed comparison is the complete address, so retain
                # that semantic check while recording the actual sent line.
                expected_current = (result.get('source_value', result.get('sent_value'))
                    if field.rule_key == 'form_5500_part_i_1f_plan_sponsor_address'
                    else result.get('sent_value'))
                verified = not values_meaningfully_different(
                    field.current_value,
                    expected_current,
                    tag=field.ftw_tag,
                )
                result["status"] = "VERIFIED" if verified else "NEEDS_CORRECTION"
                result["returned_value"] = field.current_value
                result["reason"] = (
                    "Confirmed by FT Williams read-back."
                    if verified
                    else "FT Williams still returns a different value."
                )

        attempted_count = max(existing_review.update_attempted_count, len(results))
        confirmed_count = sum(result.get("status") == "VERIFIED" for result in results)
        remaining_count = max(0, attempted_count - confirmed_count)
        verification_success = existing_review.update_verification_success
        if current_query_success:
            verification_success = remaining_count == 0
        return {
            "attempted_count": attempted_count,
            "confirmed_count": confirmed_count,
            "remaining_count": remaining_count,
            "results": results,
            "verification_attempted": existing_review.update_verification_attempted or current_query_success,
            "verification_success": verification_success,
        }

    async def _verify_update_readback(self, review: FTWilliamsReview) -> dict:
        all_request_xmls: list[str] = []
        all_response_xmls: list[str] = []
        latest_mismatches: list[dict] = []
        # FT Williams can acknowledge an update before every Schedule A and
        # nested broker row is visible to subsequent query calls. Give the
        # vendor read model enough time to converge before declaring a real
        # verification failure.
        max_attempts = 8
        for attempt in range(max_attempts):
            result = await self._verify_update_readback_once(review)
            all_request_xmls.extend(result["request_xmls"])
            all_response_xmls.extend(result["response_xmls"])
            latest_mismatches = result["mismatches"]
            if not latest_mismatches:
                return {
                    "success": True,
                    "mismatches": [],
                    "request_xml": "\n\n".join(all_request_xmls) or None,
                    "response_xml": "\n\n".join(all_response_xmls) or None,
                    "observations": result.get("observations", []),
                }
            if attempt < max_attempts - 1:
                await asyncio.sleep(min(2**attempt, 5))
        return {
            "success": False,
            "mismatches": latest_mismatches,
            "request_xml": "\n\n".join(all_request_xmls) or None,
            "response_xml": "\n\n".join(all_response_xmls) or None,
            "observations": result.get("observations", []),
        }

    @staticmethod
    def _schedule_a_verification_confirms_corruption(mismatches: list[dict]) -> bool:
        """Restore only when read-back proves the replacement set was damaged.

        A rejected or normalized field is not evidence that a Schedule A was
        deleted. Replacing the full set again in that situation creates more
        risk. Missing schedules and changed broker-row counts are structural
        failures and are safe reasons to restore the pre-send snapshot.
        """
        for mismatch in mismatches:
            if str(mismatch.get("form") or "") != "DOLScheduleAData":
                continue
            if str(mismatch.get("category") or "").upper() == "STRUCTURE":
                return True
            tag = str(mismatch.get("tag") or "")
            if tag in {"DOLScheduleAData", "DOLSubPartData/Broker"}:
                return True
        return False

    async def _verify_update_readback_once(self, review: FTWilliamsReview) -> dict:
        identity = self._current_query_identity_from_review(review)
        request_xmls: list[str] = []
        response_xmls: list[str] = []
        mismatches: list[dict] = []
        form_documents = self._update_documents(review.update_xml_5500, "DOL5500Data")
        observations: list[dict] = []
        schedule_documents = self._schedule_update_documents_with_sequences(review)

        if form_documents:
            response = await self.ftwilliams.run_query(
                FTWilliamsQueryRequest(operation="query_5500", send=True, **identity)
            )
            request_xmls.append(response.request_xml)
            if response.raw_response:
                response_xmls.append(response.raw_response)
            status = next(
                (
                    item
                    for item in response.statuses
                    if str(item.error_code or "") == "0" and item.query_results
                ),
                None,
            )
            if not response.success or not status:
                mismatches.append(
                    {
                        "form": "DOL5500Data",
                        "tag": "DOL5500Data",
                        "reason": response.error or self._status_error(response.statuses) or "Current Form 5500 could not be read back.",
                    }
                )
            else:
                observations.append({"form_type": FormType.FORM_5500.value, "values": dict(status.query_results)})
                mismatches.extend(
                    self._compare_readback_document(
                        FormType.FORM_5500,
                        form_documents[0],
                        status.query_results,
                    )
                )

        if schedule_documents:
            statuses, schedule_requests, schedule_responses, schedule_error = await self._query_schedule_a_readback(
                review,
                identity,
                # Transaction type 2 replaces the complete Schedule A set.
                # Always scan the full set so added, duplicated, or leftover
                # records cannot pass verification unnoticed.
                require_full_scan=True,
            )
            request_xmls.extend(schedule_requests)
            response_xmls.extend(schedule_responses)
            if schedule_error:
                mismatches.append({
                    "form": "DOLScheduleAData",
                    "tag": "Schedule A query",
                    "category": "QUERY",
                    "reason": schedule_error,
                })
                return {
                    "mismatches": mismatches,
                    "request_xmls": request_xmls,
                    "response_xmls": response_xmls,
                    "observations": observations,
                }
            unused_statuses = list(statuses)
            for document in schedule_documents:
                matched = self._match_readback_schedule_status(document, unused_statuses)
                if not matched:
                    mismatches.append(
                        {
                            "form": "DOLScheduleAData",
                            "tag": "DOLScheduleAData",
                            "category": "STRUCTURE",
                            "expected": document.get("InsContractNum") or document.get("InsCarrierName") or "Schedule A",
                            "reason": schedule_error or "The sent Schedule A record could not be found during read-back.",
                        }
                    )
                    continue
                unused_statuses.remove(matched)
                observations.append({"form_type": FormType.SCHEDULE_A.value,
                    "expected_sequence": document.get("__ftw_seq_no"),
                    "actual_sequence": matched.ftw_seq_no,
                    "values": dict(matched.query_results), "broker_rows": deepcopy(matched.query_subparts)})
                mismatches.extend(
                    self._compare_readback_document(
                        FormType.SCHEDULE_A,
                        document,
                        matched.query_results,
                        actual_subparts=matched.query_subparts,
                    )
                )
            if unused_statuses:
                mismatches.append(
                    {
                        "form": "DOLScheduleAData",
                        "tag": "DOLScheduleAData",
                        "category": "STRUCTURE",
                        "expected": len(schedule_documents),
                        "actual": len(statuses),
                        "reason": "FT Williams returned additional Schedule A records after replacement.",
                    }
                )

        if not form_documents and not schedule_documents:
            mismatches.append(
                {
                    "form": "FTW",
                    "tag": "DataBatch",
                    "reason": "No sent FT Williams documents were available for read-back verification.",
                }
            )
        return {
            "mismatches": mismatches,
            "request_xmls": request_xmls,
            "response_xmls": response_xmls,
            "observations": observations,
        }

    def _schedule_update_documents_with_sequences(self, review: FTWilliamsReview) -> list[dict]:
        documents = self._update_documents(review.update_xml_schedule_a, "DOLScheduleAData")
        # Replace-style XML is built in schedule_a_records order. Keep the
        # original FTW sequence beside each parsed document so identity-poor
        # legacy rows can be matched unambiguously during read-back without
        # adding an unsupported element to the outbound XML.
        for index, document in enumerate(documents):
            if index >= len(review.schedule_a_records or []):
                break
            sequence = str((review.schedule_a_records[index] or {}).get("ftw_seq_no") or "").strip()
            if sequence:
                document["__ftw_seq_no"] = sequence
        return documents

    async def _query_schedule_a_readback(
        self,
        review: FTWilliamsReview,
        identity: dict,
        *,
        require_full_scan: bool,
    ) -> tuple[list[FTWilliamsStatusItem], list[str], list[str], str | None]:
        known_sequences = sorted(
            {
                str(record.get("ftw_seq_no") or "").strip()
                for record in review.schedule_a_records or []
                if str(record.get("ftw_seq_no") or "").strip()
            },
            key=self._sequence_sort_key,
        )
        if require_full_scan or not known_sequences:
            return await self._query_schedule_a_statuses(identity)

        responses = await asyncio.gather(
            *(
                self.ftwilliams.run_query(
                    FTWilliamsQueryRequest(
                        operation="query_schedule_a",
                        send=True,
                        ftw_seq_no=sequence,
                        **identity,
                    )
                )
                for sequence in known_sequences
            )
        )
        statuses: list[FTWilliamsStatusItem] = []
        request_xmls: list[str] = []
        response_xmls: list[str] = []
        errors: list[str] = []
        for sequence, response in zip(known_sequences, responses):
            request_xmls.append(response.request_xml)
            if response.raw_response:
                response_xmls.append(response.raw_response)
            if response.success:
                for status in response.statuses:
                    if not status.ftw_seq_no:
                        status.ftw_seq_no = sequence
                    if str(status.error_code or "") == "0" and status.query_results:
                        statuses.append(status)
            else:
                error = response.error or self._status_error(response.statuses, ignore_error_codes={"59"})
                if error:
                    errors.append(error)
        returned_sequences = {
            str(status.ftw_seq_no or "").strip()
            for status in statuses
            if str(status.ftw_seq_no or "").strip()
        }
        if set(known_sequences) - returned_sequences:
            scanned, scan_requests, scan_responses, scan_error = await self._query_schedule_a_statuses(identity)
            statuses = self._merge_schedule_statuses(statuses, scanned)
            request_xmls.extend(scan_requests)
            response_xmls.extend(scan_responses)
            if scan_error:
                errors.append(scan_error)
        return statuses, request_xmls, response_xmls, "; ".join(errors) or None

    def _update_documents(self, xml: str | None, data_tag: str) -> list[dict]:
        if not xml:
            return []
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            return []
        metadata = {
            "TransactionType",
            "EditCheck",
            "CustomerID",
            "PlanID",
            "FTWCustomerID",
            "FTWPlanID",
            "FTWSeqNo",
            "Year",
        }
        documents: list[dict] = []
        for element in root.findall(f".//{data_tag}"):
            ftw_seq_no = str(element.findtext("FTWSeqNo") or "").strip()
            values = {
                child.tag: str(child.text or "").strip()
                for child in list(element)
                if child.tag not in metadata and str(child.text or "").strip()
            }
            subparts: dict[str, list[dict[str, str]]] = {}
            for container in element.findall("./DOLSubPartData"):
                if data_tag == "DOLScheduleAData" and len(container) == 0:
                    subparts["Broker"] = []
                for record in list(container):
                    row = {
                        child.tag: str(child.text or "").strip()
                        for child in list(record)
                    }
                    if row:
                        subparts.setdefault(record.tag, []).append(row)
            if subparts:
                values["__subparts__"] = subparts
            if ftw_seq_no:
                values["__ftw_seq_no"] = ftw_seq_no
            if values:
                documents.append(values)
        return documents

    def _match_readback_schedule_status(
        self,
        expected: dict[str, str],
        statuses: list[FTWilliamsStatusItem],
    ) -> FTWilliamsStatusItem | None:
        if not statuses:
            return None
        expected_seq_no = str(expected.get("__ftw_seq_no") or "").strip()
        if expected_seq_no:
            exact_sequence_matches = [
                status
                for status in statuses
                if str(status.ftw_seq_no or "").strip() == expected_seq_no
            ]
            if len(exact_sequence_matches) == 1:
                _, conflicts = self._readback_schedule_identity_score(expected, exact_sequence_matches[0])
                if not conflicts:
                    return exact_sequence_matches[0]
        scored: list[tuple[int, FTWilliamsStatusItem]] = []
        for status in statuses:
            score, conflicts = self._readback_schedule_identity_score(expected, status)
            if not conflicts and score > 0:
                scored.append((score, status))
        if not scored:
            return statuses[0] if not expected_seq_no and len(statuses) == 1 else None
        scored.sort(key=lambda item: (-item[0], self._sequence_sort_key(item[1].ftw_seq_no)))
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None
        return scored[0][1]

    def _readback_schedule_identity_score(
        self,
        expected: dict[str, str],
        status: FTWilliamsStatusItem,
    ) -> tuple[int, int]:
        score = 0
        conflicts = 0
        identity_tags = [
            ("InsContractNum", 8),
            ("InsCarrierEIN", 7),
            ("InsCarrierNAICCode", 6),
            ("InsCarrierName", 4),
            ("ScheduleDesc", 3),
        ]
        for tag, weight in identity_tags:
            expected_value = expected.get(tag)
            actual_value = self._readback_value(status.query_results, FormType.SCHEDULE_A, tag)
            if not expected_value or not actual_value:
                continue
            if self._readback_values_equal(expected_value, actual_value):
                score += weight
            elif tag in {"InsContractNum", "InsCarrierEIN", "InsCarrierNAICCode"}:
                conflicts += 1
        return score, conflicts

    def _compare_readback_document(
        self,
        form_type: FormType,
        expected: dict,
        actual: dict[str, str],
        *,
        actual_subparts: dict[str, list[dict[str, str]]] | None = None,
    ) -> list[dict]:
        mismatches: list[dict] = []
        for tag, expected_value in expected.items():
            if tag in {"__subparts__", "__ftw_seq_no"}:
                continue
            actual_value = self._readback_value(actual, form_type, tag)
            if actual_value is None:
                mismatches.append(
                    {
                        "form": form_type.value,
                        "tag": tag,
                        "expected": expected_value,
                        "actual": None,
                        "reason": "FT Williams did not return this sent field during read-back.",
                    }
                )
                continue
            if not self._readback_values_equal(expected_value, actual_value, tag=tag):
                mismatches.append(
                    {
                        "form": form_type.value,
                        "tag": tag,
                        "expected": expected_value,
                        "actual": actual_value,
                        "reason": "FT Williams returned a different value after the update.",
                    }
                )
        expected_brokers = list((expected.get("__subparts__") or {}).get("Broker") or [])
        if form_type == FormType.SCHEDULE_A and "Broker" in (expected.get("__subparts__") or {}):
            actual_brokers = schedule_a_broker_multipart_rows(
                actual,
                query_subparts=actual_subparts,
                preserve_zero_compensation=True,
            )
            if len(actual_brokers) != len(expected_brokers):
                mismatches.append(
                    {
                        "form": form_type.value,
                        "tag": "DOLSubPartData/Broker",
                        "category": "STRUCTURE",
                        "expected": len(expected_brokers),
                        "actual": len(actual_brokers),
                        "reason": "FT Williams returned a different broker row count after the update.",
                    }
                )
            matched_actual_brokers = self._match_readback_broker_rows(expected_brokers, actual_brokers)
            for index, expected_broker in enumerate(expected_brokers):
                actual_broker = matched_actual_brokers[index] if index < len(matched_actual_brokers) else {}
                for tag, expected_value in expected_broker.items():
                    actual_value = actual_broker.get(tag, "" if expected_value == "" else None)
                    if actual_value is None or not self._readback_values_equal(expected_value, actual_value, tag=tag):
                        mismatches.append(
                            {
                                "form": form_type.value,
                                "tag": f"Broker[{index + 1}]/{tag}",
                                "expected": expected_value,
                                "actual": actual_value,
                                "reason": "FT Williams returned a different broker value after the update.",
                            }
                        )
        return mismatches

    def _match_readback_broker_rows(
        self,
        expected_rows: list[dict[str, str]],
        actual_rows: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        """Match FT Williams broker rows by stable identity, not response order."""
        unused = set(range(len(actual_rows)))
        matched: list[dict[str, str]] = []
        for expected in expected_rows:
            expected_name, expected_address = self._broker_readback_identity(expected)
            candidates: list[int] = []
            if expected_name and expected_address:
                candidates = [
                    index
                    for index in unused
                    if self._broker_readback_identity(actual_rows[index])
                    == (expected_name, expected_address)
                ]
                if len(candidates) > 1:
                    candidates = self._disambiguate_readback_broker_candidates(
                        expected,
                        actual_rows,
                        candidates,
                    )
            if expected_name:
                if len(candidates) != 1:
                    candidates = [
                        index
                        for index in unused
                        if self._broker_readback_identity(actual_rows[index])[0] == expected_name
                    ]
                    if len(candidates) > 1:
                        candidates = self._disambiguate_readback_broker_candidates(
                            expected,
                            actual_rows,
                            candidates,
                        )
            if len(candidates) != 1 and expected_address:
                address_candidates = [
                    index
                    for index in unused
                    if self._broker_readback_identity(actual_rows[index])[1] == expected_address
                ]
                if len(address_candidates) == 1:
                    candidates = address_candidates
            if len(candidates) != 1 and len(unused) == 1 and len(expected_rows) == 1:
                candidates = list(unused)
            if len(candidates) == 1:
                selected = candidates[0]
                unused.remove(selected)
                matched.append(actual_rows[selected])
            else:
                matched.append({})
        return matched

    def _disambiguate_readback_broker_candidates(
        self,
        expected: dict[str, str],
        actual_rows: list[dict[str, str]],
        candidates: list[int],
    ) -> list[int]:
        """Use the complete broker business row when name/address are duplicated."""
        ranked: list[tuple[int, int, int]] = []
        for index in candidates:
            matches = 0
            conflicts = 0
            actual = actual_rows[index]
            for tag, expected_value in expected.items():
                actual_value = actual.get(tag)
                if actual_value is None:
                    continue
                if self._readback_values_equal(expected_value, actual_value, tag=tag):
                    matches += 1
                else:
                    conflicts += 1
            ranked.append((conflicts, -matches, index))
        ranked.sort()
        if not ranked:
            return []
        best_key = ranked[0][:2]
        best = [index for conflicts, negative_matches, index in ranked if (conflicts, negative_matches) == best_key]
        return best if len(best) == 1 else candidates

    @staticmethod
    def _broker_readback_identity(row: dict[str, str]) -> tuple[str, str]:
        def normalized(value: object) -> str:
            return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())

        name = normalized(row.get("NameXX"))
        address = normalized(
            " ".join(
                str(row.get(tag) or "")
                for tag in ("AddressLine1XX", "AddressLine2XX", "CityXX", "StateXX", "ZipCodeXX")
            )
        )
        return name, address

    def _readback_value(
        self,
        actual: dict[str, str],
        form_type: FormType,
        update_tag: str,
    ) -> str | None:
        candidates = self._readback_tag_candidates(form_type, update_tag)
        actual_by_key = {str(key or "").casefold(): str(value or "").strip() for key, value in actual.items()}
        for candidate in candidates:
            value = actual_by_key.get(candidate.casefold())
            if value is not None:
                return value
        return None

    def _readback_tag_candidates(self, form_type: FormType, update_tag: str) -> list[str]:
        if form_type == FormType.FORM_5500:
            mapped = next(
                (
                    FORM_5500_CURRENT_TAGS_BY_RULE.get(rule_key)
                    for rule_key, tag in FORM_5500_UPDATE_TAGS_BY_RULE.items()
                    if tag == update_tag
                ),
                None,
            )
        else:
            mapped = next(
                (
                    SCHEDULE_A_CURRENT_TAGS_BY_RULE.get(rule_key)
                    for rule_key, tag in SCHEDULE_A_TAGS_BY_RULE.items()
                    if tag == update_tag
                ),
                None,
            )
        candidates = [update_tag]
        if mapped and mapped not in candidates:
            candidates.append(mapped)
        dynamic = re.fullmatch(r"(CommPdAmt|FeesPdAmt|FeesPdText|Code)(\d+)", update_tag)
        if dynamic:
            indexed = f"{dynamic.group(1)}0{dynamic.group(2)}"
            if indexed not in candidates:
                candidates.append(indexed)
        return candidates

    def _readback_values_equal(
        self,
        expected: object,
        actual: object,
        *,
        tag: str | None = None,
    ) -> bool:
        # FT Williams commonly stores monetary inputs as whole dollars.  Use
        # the same tag-aware normalization as the review table so harmless
        # cents rounding and indicator encodings do not become false failures.
        return not values_meaningfully_different(actual, expected, tag=tag)

    def _approval_blocking_error(self, fields: list[ExtractedField]) -> str | None:
        high_missing = len(
            [
                field
                for field in fields
                if field.status == ExtractedFieldStatus.MISSING and field.priority == FieldPriority.HIGH
            ]
        )
        unmapped = len([field for field in fields if field.status == ExtractedFieldStatus.UNMAPPED])
        if not high_missing and not unmapped:
            return None
        parts = []
        if high_missing:
            parts.append(f"{high_missing} high-priority missing field{'s' if high_missing != 1 else ''}")
        if unmapped:
            parts.append(f"{unmapped} unmapped field{'s' if unmapped != 1 else ''}")
        return f"Resolve {' and '.join(parts)} before approving this filing."

    def _review_validation_blocking_error(
        self,
        review: FTWilliamsReview,
        *,
        fields: list[ExtractedField] | None = None,
        action: str = "approving this filing",
        selected_field_ids: list[str] | None = None,
        include_brokers: bool = True,
    ) -> str | None:
        comparisons = review.fields or []
        if fields:
            original_fields = list(fields)
            # Approval reloads the immutable extraction evidence from storage.
            # Reapply the same cross-document identity reconciliation used to
            # prepare the review before validating or sending.  Otherwise a
            # source phrase such as "and affiliates" can incorrectly block a
            # worksheet-confirmed legal carrier name that is already present
            # in the prepared comparison and outbound XML.
            fields = self._fields_with_plan_worksheet_identity(
                fields,
                self._normalized_schedule_a_worksheet_summaries(
                    review.schedule_a_worksheet_summaries
                ),
            )
            safe_form_fields = self._safe_update_fields(
                fields,
                FormType.FORM_5500,
                review.form_5500_current_values or {},
            )
            safe_schedule_fields = self._safe_update_fields(
                fields,
                FormType.SCHEDULE_A,
                review.schedule_a_current_values or {},
                has_structured_schedule_a_brokers=bool(review.schedule_a_broker_rows) or review.schedule_a_broker_roster is not None,
            )
            comparisons = self._comparison_fields(
                fields,
                review.form_5500_current_values or {},
                review.schedule_a_current_values or {},
                update_fields=[*safe_form_fields, *safe_schedule_fields],
                schedule_a_contract_type=review.schedule_a_contract_type,
                worksheet_summaries=review.schedule_a_worksheet_summaries,
            )
            self._mark_plan_worksheet_conflicts(
                comparisons,
                fields,
                review.schedule_a_worksheet_summaries,
                verified_source_sha256=self._complete_roster_source_sha256(review.schedule_a_broker_rows,review.schedule_a_broker_roster),
            )
            self._mark_structured_broker_comparisons(comparisons, review.schedule_a_broker_rows, roster=review.schedule_a_broker_roster)
            rebuilt = review.model_copy(update={"fields":comparisons})
            self._apply_preserved_current_decisions(None,original_fields,rebuilt)
        field_issues = [
            field
            for field in comparisons
            if field.validation_blocking
            and (selected_field_ids is None or field.field_id in selected_field_ids)
            and (
                field.form_type != FormType.SCHEDULE_A
                or review.schedule_a_contract_type is None
                or schedule_a_contract_type_allows_rule(
                    review.schedule_a_contract_type,
                    field.rule_key,
                )
            )
        ]
        broker_issue = None
        automatic_merge = bool(review.schedule_a_broker_roster and review.schedule_a_broker_roster.write_strategy == 'MERGE')
        if include_brokers and not automatic_merge and ((review.schedule_a_broker_roster and review.schedule_a_broker_roster.mode != "REPLACE")
                                or (review.schedule_a_broker_rows and not broker_roster_is_complete(review.schedule_a_broker_rows, review.schedule_a_broker_roster))):
            broker_issue = "The source broker roster needs completeness/payment review; existing FTWilliam brokers must be preserved"
        if include_brokers and review.schedule_a_broker_rows and not automatic_merge:
            try:
                schedule_a_broker_update_values(review.schedule_a_broker_rows, require_complete=True)
            except FTWPayloadValidationError as exc:
                broker_issue = self._friendly_broker_validation_error(exc)
        if not field_issues and not broker_issue:
            return None
        parts: list[str] = []
        if field_issues:
            parts.append(
                f"{len(field_issues)} FT Williams field validation issue"
                f"{'s' if len(field_issues) != 1 else ''}"
            )
        if broker_issue:
            parts.append(broker_issue)
        field_details = "; ".join(
            f"{field.label or field.ftw_tag or 'FT Williams field'} — "
            f"{field.validation_message or 'the proposed value is not valid'}"
            for field in field_issues[:3]
        )
        more_issue_count = max(0, len(field_issues) - 3)
        if more_issue_count:
            field_details = f"{field_details}; and {more_issue_count} more"
        details = "; ".join(detail for detail in (field_details, broker_issue) if detail)
        return (
            f"Fix {' and '.join(parts)}. "
            f"{details}. "
            f"Resolve this before {action}."
        )

    def _effective_schedule_a_classification(
        self,
        filing,
        computed: ScheduleAClassification,
        *,
        preserve_confirmed: bool = False,
    ) -> ScheduleAClassification:
        if (
            preserve_confirmed
            and filing.schedule_a_contract_type_confirmed
            and filing.schedule_a_contract_type not in {
                ScheduleAContractType.UNKNOWN,
                ScheduleAContractType.NEEDS_REVIEW,
            }
        ):
            return ScheduleAClassification(
                filing.schedule_a_contract_type,
                filing.schedule_a_contract_type_reason or "Preserved during an isolated field decision.",
                filing.schedule_a_contract_type_confidence,
                tuple(filing.schedule_a_contract_type_evidence or []),
            )
        return computed

    def _schedule_a_contract_type_block_reason(
        self,
        contract_type: ScheduleAContractType,
        mismatch: bool,
        confirmed: bool,
    ) -> str | None:
        if contract_type in {ScheduleAContractType.UNKNOWN, ScheduleAContractType.NEEDS_REVIEW}:
            return "Confirm whether this Schedule A is experience-rated or nonexperience-rated before approving or sending."
        if mismatch and not confirmed:
            return "Schedule A contract type differs from FT Williams current data. Confirm the correct classification before approving or sending."
        return None

    def _review_contract_type_block_reason(self, review: FTWilliamsReview) -> str | None:
        return self._schedule_a_contract_type_block_reason(
            review.schedule_a_contract_type,
            bool(review.schedule_a_contract_type_mismatch),
            bool(review.schedule_a_contract_type_confirmed),
        )

    async def _record_update_failure(self, repo, filing_id: str, review: FTWilliamsReview, error_message: str) -> None:
        review.status = FTWilliamsReviewStatus.UPDATE_FAILED
        review.error_message = error_message
        review.client_error = self._normalize_review_error(error_message, review.fields)
        self._activate_failure(review, error_message)
        await repo.upsert_ftwilliams_review(review)
        await repo.update_filing(
            filing_id,
            {
                "status": FilingStatus.FAILED,
                "error_message": error_message,
            },
        )
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_FAILED",
                message="FT Williams update failed.",
                details={
                    "error": error_message,
                    "error_code": review.active_failure_client_error.code if review.active_failure_client_error else None,
                    "operation_diagnostics": [item.model_dump(mode="json") for item in review.update_diagnostics],
                    "edit_check_issues": [
                        item.model_dump(mode="json")
                        for item in (
                            review.edit_check_final_issues
                            or review.edit_check_baseline_issues
                            or []
                        )
                    ],
                },
            )
        )

    def _can_finalize_reconciled_noop(
        self,
        review: FTWilliamsReview,
        *,
        had_active_failure: bool,
    ) -> bool:
        """Resolve a retry only when fresh data proves no update remains."""
        has_outbound_payload = bool(
            (review.update_xml_5500 and "DOL5500Data" in review.update_xml_5500)
            or (review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a)
        )
        if has_outbound_payload or not review.current_query_success or review.current_query_complete is False:
            return False
        if ((review.schedule_a_broker_roster and (review.schedule_a_broker_roster.mode != 'REPLACE' and review.schedule_a_broker_roster.write_strategy != 'MERGE'))
                or (review.schedule_a_broker_rows and not review.schedule_a_broker_match_complete)):
            return False
        if had_active_failure and review.update_attempted_count == 0:
            # A preflight failure never wrote anything. Another authorized
            # sibling or user may since have saved the desired values. Close
            # that case as a verified no-op, without inventing a send receipt.
            return bool(
                review.current_query_complete is True and review.current_year_exists
                and review.ftw_editable is True and not review.bring_forward_required
                and review.update_remaining_count == 0 and not review.update_verification_mismatches
                and not review.broker_updates_pending
                and not any(field.validation_blocking or field.decision in {
                    FTWFieldDecision.BLOCKED, FTWFieldDecision.CONFLICT,
                } or (field.changed and field.update_included) for field in review.fields)
                and not self._review_has_broker_updates(review)
            )
        if had_active_failure:
            return bool(
                review.update_attempted_count > 0
                and review.update_remaining_count == 0
                and review.update_verification_attempted
                and review.update_verification_success is True
            )
        return bool(
            not any(field.changed and field.update_included for field in review.fields)
            and not self._review_has_broker_updates(review)
        )

    async def _record_reconciled_noop_success(
        self,
        repo,
        filing_id: str,
        review: FTWilliamsReview,
        *,
        reason: str,
        manual_selection: bool = False,
    ) -> FTWilliamsReview:
        """Close a freshly verified no-op without issuing an FT Williams write."""
        review.status = FTWilliamsReviewStatus.UPDATE_SENT
        review.error_message = None
        review.client_error = None
        review.query_access_verified = True
        review.update_verification_attempted = True
        review.update_verification_success = True
        review.update_verification_mismatches = []
        review.update_verification_request_xml = review.query_request_xml
        review.update_verification_response_xml = review.query_response_xml
        review.update_confirmed_count = review.update_attempted_count
        review.update_remaining_count = 0
        review.active_failure = False
        review.active_failure_reason = None
        review.active_failure_client_error = None
        review.active_failure_type = None
        review.active_failure_issue_count = None
        review.active_failure_issue_groups = []
        review.active_failure_at = None
        review.failure_dismissed_at = None
        review.failure_dismissed_reason = None

        await repo.upsert_ftwilliams_review(review)
        await repo.update_filing(
            filing_id,
            {
                "status": FilingStatus.NEEDS_REVIEW if manual_selection else FilingStatus.APPROVED,
                **({} if manual_selection else {"approved_at": datetime.utcnow()}),
                "error_message": None,
            },
        )
        await repo.add_event(
            ReviewEvent(
                filing_id=filing_id,
                type="FTWILLIAMS_UPDATE_RECONCILED",
                reason=reason,
            )
        )
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_RECONCILED",
                message=(
                    "A fresh FT Williams read confirmed the previously accepted values; "
                    "no duplicate update was sent."
                    if review.update_attempted_count else
                    "Fresh FT Williams data already matches the selected values; no update was sent."
                ),
                details={
                    "updated_field_count": review.update_confirmed_count,
                    "update_attempted_count": review.update_attempted_count,
                    "update_confirmed_count": review.update_confirmed_count,
                    "update_remaining_count": 0,
                    "verification_attempted": True,
                    "verification_success": True,
                    "write_skipped": True,
                    "query_access_verified": True,
                },
            )
        )
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_FAILURE_RESOLVED",
                message="Previous FT Williams update failure was resolved by fresh read-back verification.",
                details={
                    "updated_field_count": review.update_confirmed_count,
                    "write_skipped": True,
                },
            )
        )
        return review

    async def _record_ambiguous_update(
        self,
        repo,
        filing_id: str,
        review: FTWilliamsReview,
        attempted_fields: dict,
        attempted_field_keys: set[str],
        responses: list,
        *,
        verification: dict | None = None,
        schedule_a_restore: dict | None = None,
        recovery_responses: list | None = None,
        manual_selection: bool = False,
    ) -> FTWilliamsReview:
        schedule_a_restore = schedule_a_restore or {
            "attempted": False,
            "success": None,
            "response_xml": None,
            "verification_request_xml": None,
            "verification_response_xml": None,
            "verification_mismatches": [],
        }
        recovery_responses = list(recovery_responses or [])
        error_details = "; ".join(
            filter(
                None,
                [response.error or self._status_error(response.statuses) for response in responses],
            )
        )
        error_message = (
            "FT Williams received the update request, but its response was empty or malformed, so the update "
            "could not be confirmed. The last valid FT Williams snapshot was preserved; verify the result before retrying."
        )
        if error_details:
            error_message = f"{error_message} {error_details}"
        if schedule_a_restore["attempted"]:
            if schedule_a_restore["success"]:
                error_message += " The original Schedule A records were automatically restored and verified."
            else:
                error_message += " Automatic restoration could not be verified; manual FT Williams recovery is required."

        review = review.model_copy(deep=True)
        review.status = FTWilliamsReviewStatus.UPDATE_UNKNOWN
        review.current_query_success = False
        review.bring_forward_required = False
        review.update_response_xml = "\n\n".join(
            filter(
                None,
                [response.raw_response or response.error or self._status_error(response.statuses) for response in responses],
            )
        ) or None
        review.update_verification_attempted = verification is not None
        review.update_verification_success = False if verification is not None else None
        review.update_verification_mismatches = list((verification or {}).get("mismatches") or [])
        review.update_verification_request_xml = (verification or {}).get("request_xml")
        review.update_verification_response_xml = (verification or {}).get("response_xml")
        review.schedule_a_restore_attempted = bool(schedule_a_restore["attempted"])
        review.schedule_a_restore_success = schedule_a_restore["success"]
        review.schedule_a_restore_response_xml = schedule_a_restore["response_xml"]
        review.schedule_a_restore_verification_request_xml = schedule_a_restore["verification_request_xml"]
        review.schedule_a_restore_verification_response_xml = schedule_a_restore["verification_response_xml"]
        review.schedule_a_restore_verification_mismatches = list(
            schedule_a_restore["verification_mismatches"] or []
        )
        review.update_attempted_count = len(attempted_field_keys)
        review.update_confirmed_count = 0
        review.update_remaining_count = len(attempted_field_keys)
        review.update_retry_count = 0
        review.update_diagnostics = self._operation_diagnostics([*responses, *recovery_responses])
        review.update_results = [
            {
                **attempted_fields[key],
                "status": "VERIFICATION_REQUIRED",
                "reason": "FT Williams returned no usable confirmation. Verify the current value before retrying.",
            }
            for key in attempted_field_keys
            if key in attempted_fields
        ]
        review.error_message = error_message
        review.client_error = self._normalize_review_error(error_message, review.fields)
        self._activate_failure(review, error_message)
        await repo.upsert_ftwilliams_review(review)
        await repo.update_filing(
            filing_id,
            {
                "status": FilingStatus.FAILED,
                "error_message": error_message,
            },
        )
        await repo.add_event(ReviewEvent(filing_id=filing_id, type="FTW_UPDATE" if manual_selection else "APPROVE_AND_FTW_UPDATE", reason=""))
        await repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTWILLIAMS_UPDATE_UNKNOWN",
                message="FT Williams update outcome requires verification.",
                details={
                    "error": error_message,
                    "update_attempted_count": len(attempted_field_keys),
                    "update_confirmed_count": 0,
                    "update_remaining_count": len(attempted_field_keys),
                    "update_retry_count": 0,
                    "verification_attempted": review.update_verification_attempted,
                    "verification_success": review.update_verification_success,
                    "schedule_a_restore_attempted": review.schedule_a_restore_attempted,
                    "schedule_a_restore_success": review.schedule_a_restore_success,
                    "error_code": review.active_failure_client_error.code if review.active_failure_client_error else None,
                    "operation_diagnostics": [item.model_dump(mode="json") for item in review.update_diagnostics],
                },
            )
        )
        return review

    def _activate_failure(self, review: FTWilliamsReview, error_message: str) -> None:
        review.active_failure = True
        review.active_failure_reason = error_message
        review.active_failure_client_error = self._normalize_review_error(error_message, review.fields)
        review.active_failure_type = classify_ftwilliams_failure(review)
        review.active_failure_issue_count = None
        review.active_failure_issue_groups = []
        review.active_failure_issue_count, review.active_failure_issue_groups = failure_issue_groups(review)
        review.active_failure_at = datetime.utcnow()
        review.failure_dismissed_at = None
        review.failure_dismissed_reason = None

    def _operation_diagnostics(self, responses: list) -> list[FTWilliamsOperationDiagnostic]:
        diagnostics: list[FTWilliamsOperationDiagnostic] = []
        for response in responses:
            raw_response = str(response.raw_response or "").strip()
            parse_failed = any(str(status.error_code or "") == "PARSE_ERROR" for status in response.statuses or [])
            edit_check_issues = (
                self.ftwilliams.parse_edit_check_issues(response.statuses or [])
                if str(response.operation or "").startswith("edit_checks")
                else []
            )
            status_error = next(
                (status for status in response.statuses or [] if str(status.error_code or "") not in {"", "0"}),
                None,
            )
            if not response.sent:
                outcome_code = "NOT_SENT"
            elif response.http_status is None:
                outcome_code = "NO_RESPONSE"
            elif not 200 <= response.http_status < 300:
                outcome_code = "HTTP_ERROR"
            elif not raw_response:
                outcome_code = "EMPTY_RESPONSE"
            elif parse_failed:
                outcome_code = "MALFORMED_RESPONSE"
            elif edit_check_issues:
                outcome_code = "EDIT_CHECK_FAILED"
            elif response.success:
                outcome_code = "ACCEPTED"
            else:
                outcome_code = "REJECTED"
            headers = response.response_headers or {}
            excerpt = re.sub(r"\s+", " ", self.ftwilliams.mask_key_id(raw_response)).strip()[:1200] or None
            diagnostics.append(
                FTWilliamsOperationDiagnostic(
                    operation=response.operation,
                    sent=response.sent,
                    http_status=response.http_status,
                    outcome_code=outcome_code,
                    response_received=bool(raw_response),
                    response_content_type=headers.get("content-type"),
                    response_content_length=headers.get("content-length"),
                    request_id=(
                        headers.get("x-request-id")
                        or headers.get("x-amzn-requestid")
                        or headers.get("x-amz-request-id")
                        or headers.get("cf-ray")
                    ),
                    elapsed_ms=response.elapsed_ms,
                    error_code=(
                        str(status_error.error_code)
                        if status_error and status_error.error_code
                        else ", ".join(dict.fromkeys(item.code for item in edit_check_issues)) or None
                    ),
                    error_description=(
                        status_error.error_desc
                        if status_error and status_error.error_desc
                        else response.error
                        or (
                            f"FT Williams returned {len(edit_check_issues)} Edit Check "
                            f"issue{'s' if len(edit_check_issues) != 1 else ''}."
                            if edit_check_issues
                            else None
                        )
                    ),
                    response_excerpt=excerpt,
                )
            )
        return diagnostics

    def _normalize_review_error(
        self,
        error_message: str | None,
        fields: list[FTWilliamsComparisonField] | None = None,
    ) -> ClientFacingError | None:
        error = normalize_client_error(error_message)
        if not error or not error.rejected_fields or not fields:
            return error

        by_tag = {field.ftw_tag: field for field in fields if field.ftw_tag}
        by_field_id = {field.field_id: field for field in fields if field.field_id}
        for field in fields:
            if not field.rule_key:
                continue
            if field.rule_key == "form_5500_part_i_1d_plan_sponsor_name":
                # Preserve labels for errors stored before the FTW schema typo
                # was corrected from SPONS_DFE_NAME0 to SPONSOR_DFE_NAME0.
                by_tag.setdefault("SPONS_DFE_NAME0", field)
            for mapping in (
                FORM_5500_TAGS_BY_RULE,
                FORM_5500_CURRENT_TAGS_BY_RULE,
                FORM_5500_UPDATE_TAGS_BY_RULE,
                SCHEDULE_A_CURRENT_TAGS_BY_RULE,
                SCHEDULE_A_TAGS_BY_RULE,
            ):
                alias_tag = mapping.get(field.rule_key)
                if alias_tag:
                    by_tag.setdefault(alias_tag, field)
        for rejected in error.rejected_fields:
            comparison = by_tag.get(rejected.tag) or by_field_id.get(rejected.field_id)
            if not comparison:
                continue
            rejected.label = rejected.label or comparison.label
            rejected.field_id = rejected.field_id or comparison.field_id
            rejected.form_type = rejected.form_type or comparison.form_type
            rejected.value = rejected.value or comparison.proposed_value
        return error

    def _missing_required_schedule_a_payload(self, review: FTWilliamsReview) -> str | None:
        if not self._schedule_a_payload_required(review):
            return None
        if review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a:
            return None
        validation_error = self._friendly_payload_validation_error(review.error_message)
        if validation_error:
            return validation_error
        return "Schedule A payload is required before sending this Form 5500 update because Schedule A is attached."

    @staticmethod
    def _friendly_payload_validation_error(error_message: str | None) -> str | None:
        message = str(error_message or "")
        if "FT Williams pre-send validation failed:" not in message:
            return None
        match = re.search(
            r"\b(Name|AddressLine1|AddressLine2|City|State|ZipCode|CommPdAmt|FeesPdAmt|FeesPdText|Code)(\d+)"
            r":(.*?) \(([^()]*)\)(?:;|$)",
            message,
        )
        if not match:
            return message[message.index("FT Williams pre-send validation failed:"):].strip()
        field, row_number, value, reason = match.groups()
        labels = {
            "Name": "Broker name",
            "AddressLine1": "Address line 1",
            "AddressLine2": "Address line 2",
            "City": "City",
            "State": "State",
            "ZipCode": "ZIP code",
            "CommPdAmt": "Commission amount",
            "FeesPdAmt": "Fee amount",
            "FeesPdText": "Fee purpose",
            "Code": "Organization code",
        }
        return f"Broker row {row_number} - {labels[field]}: {reason}. Current value: {value.strip()}"

    @staticmethod
    def _review_plan_year_block_reason(review: FTWilliamsReview) -> str | None:
        if not review.plan_year_conflict or review.plan_year_resolution:
            return None
        return (
            "Resolve the plan year conflict before approval: choose the Plan Worksheet dates "
            "or keep the current FT Williams dates for Form 5500 and every attached Schedule A."
        )

    def _schedule_a_payload_required(self, review: FTWilliamsReview) -> bool:
        return any(
            field.form_type == FormType.SCHEDULE_A
            and field.changed
            and field.update_included
            for field in review.fields or []
        )

    @staticmethod
    def _invalid_current_ftw_value(tag: str | None, value: str) -> bool:
        """Recognize a known table heading that can never be carrier identity."""
        if tag != "InsCarrierName":
            return False
        normalized = re.sub(r"[^A-Z0-9]+", " ", str(value or "").upper()).strip()
        header_tokens = {"EIN", "INSURANCE", "CARRIER", "NAIC", "CODE", "FROM", "TO"}
        return header_tokens.issubset(set(normalized.split()))

    def _corroborated_month_only_policy_tags(self, fields, current, summaries) -> set[str]:
        from app.services.schedule_a_policy_period import explicit_contract_periods

        if not summaries or not current:
            return set()
        policy = self._normalize_contract(self._field_value_by_rule(fields, "schedule_a_part_i_1d_contract_policy_number"))
        if not policy or policy == "VARIOUS" or policy != self._normalize_contract(current.get("InsContractNum") or current.get("INS_CONTRACT_NUM")):
            return set()
        rows = [row for row in summaries
                if "plan worksheet" in str(self._summary_attr(row, "source") or "").lower()
                and policy == self._normalize_contract(self._summary_attr(row, "account_number"))]
        if len(rows) != 1:
            return set()
        paired_dates = (
            ("InsPolicyFromDate", "1f_policy_year_beginning_date", "period_begin", "beginning"),
            ("InsPolicyToDate", "1g_policy_year_ending_date", "period_end", "ending"),
        )
        reasons = {
            "Automatic extraction requires a source page and source text that supports the extracted value.",
            "Confirm exact policy dates: source has month-only or conflicting contract periods.",
        }
        printed_pairs = set()
        for tag, suffix, worksheet_key, period_key in paired_dates:
            candidates = [field for field in fields if field.mapped_rule_key == f"schedule_a_part_i_{suffix}"]
            if len(candidates) != 1:
                return set()
            field = candidates[0]
            held_reasons = set((field.status_reason or "").removeprefix(
                "Extraction requires review; automatic proposal withheld. ").split("; "))
            if (field.status != ExtractedFieldStatus.LOW_CONFIDENCE or field.proposed_value
                    or field.form_type != FormType.SCHEDULE_A or field.source_document_type != DocumentType.SCHEDULE_A
                    or not field.page or not field.value
                    or not held_reasons <= reasons):
                return set()
            periods = explicit_contract_periods(field.source_text)
            if len(periods) != 1 or not periods[0].month_precision or periods[0].adjusted_to_twelve_months:
                return set()
            printed_pairs.add((periods[0].beginning, periods[0].ending))
            printed_period_value = getattr(periods[0], period_key)
            worksheet_value = self._summary_attr(rows[0], worksheet_key)
            current_value = resolve_ftw_current_value(field, current)
            if not all(self._same_date(value, printed_period_value) for value in (field.value, worksheet_value, current_value)):
                return set()
        return {item[0] for item in paired_dates} if len(printed_pairs) == 1 else set()

    def _comparison_fields(
        self,
        fields: list[ExtractedField],
        form_5500_current: dict[str, str],
        schedule_a_current: dict[str, str],
        update_fields: list[ExtractedField] | None = None,
        schedule_a_contract_type: ScheduleAContractType | None = None,
        worksheet_summaries: list | None = None,
    ) -> list[FTWilliamsComparisonField]:
        from app.services.single_value_policy import restore_single_value_proposal, scalar_issues
        from app.services.schedule_a_source_verification import _reviewer_owned
        from app.services.schedule_a_scalar_context import normalize_money_proposal
        from app.services.carrier_spelling import source_verified_carrier_spelling, source_verified_carrier_shorthand, source_verified_carrier_reporter
        from app.services.schedule_a_policy_aliases import verified_contract_equivalence
        from app.services.automatic_update_policy import AUTOMATIC_ADDRESS_RULES, usable_automatic_address
        for field in fields:
            restore_single_value_proposal(field)
            normalize_money_proposal(field)
        comparison: list[FTWilliamsComparisonField] = []
        update_field_ids = {id(field) for field in update_fields} if update_fields is not None else None
        corroborated_dates = self._corroborated_month_only_policy_tags(fields, schedule_a_current, worksheet_summaries)
        compensation_is_represented_by_checkbox = bool(
            str(schedule_a_current.get("OverrideCommissionsAndFees") or "").strip() == "1"
            and _source_reports_no_broker_compensation(fields)
        )
        checkbox_represented_rules = {
            "schedule_a_part_i_3b_amount_of_commissions",
            "schedule_a_part_i_3c_amount_of_fees",
            "schedule_a_part_i_3e_organizational_code",
        }
        for field in sorted(fields, key=lambda item: (str(item.form_type or ""), item.mapped_label or item.source_field_name)):
            scalar_blockers, scalar_warnings = scalar_issues(field)
            if field.priority == FieldPriority.IGNORE or is_retired_field(field):
                continue
            tag = resolve_ftw_current_tag(field)
            update_tag = resolve_ftw_update_tag(field)
            current_values = form_5500_current if field.form_type == FormType.FORM_5500 else schedule_a_current
            current_value = resolve_ftw_current_value(field, current_values)
            invalid_current_value = self._invalid_current_ftw_value(tag, current_value)
            orphaned_code_default = self._orphaned_organization_code_default(field, fields)
            source_less_zero_default = _is_source_less_zero_default(field)
            skip_extracted_default = source_less_zero_default or orphaned_code_default
            extracted_proposed_value = "" if skip_extracted_default else str(field.proposed_value or "")
            # A blank extraction must never visually suggest that an existing FTW
            # value will be erased. Show the retained current value in the review
            # column while still excluding blank extraction fields from updates.
            proposed_value = extracted_proposed_value if extracted_proposed_value.strip() else current_value
            update_allowed = update_field_ids is None or id(field) in update_field_ids
            update_exclusion_reason = None
            if not update_allowed and not skip_extracted_default:
                if field.form_type == FormType.FORM_5500:
                    update_exclusion_reason = self._unsafe_form_5500_field_reason(field, current_values)
                elif field.form_type == FormType.SCHEDULE_A:
                    update_exclusion_reason = self._unsafe_schedule_a_field_reason(field, fields, current_values)
            contract_type_allowed = (
                field.form_type != FormType.SCHEDULE_A
                or schedule_a_contract_type is None
                or bool(filter_schedule_a_fields_for_contract_type([field], schedule_a_contract_type))
            )
            changed = values_meaningfully_different(current_value, proposed_value, tag=tag) and contract_type_allowed
            if tag == 'InsContractNum' and verified_contract_equivalence(field,current_value,current_values=current_values):
                changed = False
                proposed_value = current_value
            if (
                field.form_type == FormType.SCHEDULE_A
                and tag == "InsContractNum"
                and (
                    self._normalize_contract(current_value) == self._normalize_contract(proposed_value)
                    or self._grouped_contract_matches_various(proposed_value, current_value)
                )
            ):
                changed = False
            validation_status = "VALID"
            validation_message = None
            validation_expected_format = self._field_expected_format(field, update_tag) if update_tag else None
            validation_normalized_value = None
            validation_blocking = False
            if extracted_proposed_value.strip() and not update_tag:
                validation_status = "UNSUPPORTED"
                validation_message = "This field is review-only and is not supported by the FT Williams update contract."
            elif extracted_proposed_value.strip() and update_tag:
                try:
                    validation_normalized_value = self._validated_field_value(field)
                except FTWPayloadValidationError as exc:
                    issue = exc.issues[0]
                    validation_status = "INVALID"
                    validation_message = issue.reason
                    validation_blocking = True
            if update_exclusion_reason:
                validation_status = "REVIEW_REQUIRED"
                validation_message = update_exclusion_reason
                validation_blocking = True
            if source_less_zero_default and current_value.strip() and update_tag:
                try:
                    self._validated_field_value(field.model_copy(update={"proposed_value": current_value}))
                except FTWPayloadValidationError as exc:
                    validation_status = "INVALID"
                    validation_message = "The current FT Williams value needs review: " + exc.issues[0].reason
                    validation_blocking = True
            retains_matching_current = (
                field.form_type == FormType.SCHEDULE_A
                and field.status == ExtractedFieldStatus.LOW_CONFIDENCE
                and not extracted_proposed_value.strip()
                and current_value.strip()
                and str(field.value or "").strip()
                and (tag in corroborated_dates or field.status_reason in (
                    "Extraction requires review; automatic proposal withheld.",
                    "Extraction requires review; automatic proposal withheld. "
                    "Automatic extraction requires a source page and source text that supports the extracted value.",
                ))
                and not values_meaningfully_different(current_value, field.value, tag=tag)
            )
            if (
                scalar_blockers and field.status == ExtractedFieldStatus.LOW_CONFIDENCE
                and not retains_matching_current and not source_less_zero_default
            ):
                validation_status = 'REVIEW_REQUIRED'
                validation_message = '; '.join(scalar_blockers)
                validation_blocking = True
            if not contract_type_allowed:
                validation_status = "NOT_APPLICABLE"
                validation_message = (
                    "This field does not apply to the selected Schedule A contract type and will not be sent."
                )
                validation_expected_format = None
                validation_normalized_value = None
                validation_blocking = False
            if retains_matching_current and not invalid_current_value:
                validation_status='VALID'
                validation_message=None
                validation_blocking=False
            if (
                tag == "InsCarrierName"
                and current_value.strip()
                and extracted_proposed_value.strip()
                and not changed
            ):
                # A rule may reject trade-name or DBA wording for a value that
                # FT Williams already stores as the same carrier.  Since no
                # write is needed, that formatting rule must not manufacture a
                # blocking decision.
                validation_status = "VALID"
                validation_message = None
                validation_blocking = False
            retained_matching_noop = False
            noop_candidate = extracted_proposed_value.strip() or str(field.value or "").strip()
            verified_carrier_shorthand = tag == "InsCarrierName" and source_verified_carrier_shorthand(field,fields,current_values)
            verified_carrier_reporter = tag == "InsCarrierName" and source_verified_carrier_reporter(field,fields,current_values)
            if (field.form_type == FormType.SCHEDULE_A and update_tag
                    and tag not in {"InsFailProvideInfoInd", "InsCarrierEIN", "InsContractNum"} and not skip_extracted_default
                    and current_value.strip() and noop_candidate and not invalid_current_value
                    and (not values_meaningfully_different(current_value, noop_candidate, tag=tag)
                         or verified_carrier_shorthand or verified_carrier_reporter)):
                try:
                    # Retaining an already stored value is not approval of its
                    # extraction. Require a valid field format, keep source
                    # errors untouched, and exclude this value from the write.
                    self._validated_field_value(field.model_copy(update={"proposed_value":noop_candidate}))
                except FTWPayloadValidationError:
                    pass
                else:
                    retained_matching_noop = True
                    retains_matching_current = True
                    changed = False
                    validation_status = "VALID"
                    validation_message = "The existing FT Williams value is retained without a write; extracted source checks remain recorded."
                    validation_blocking = False
                    if verified_carrier_shorthand or verified_carrier_reporter:
                        proposed_value = current_value
            update_included = bool(
                tag
                and extracted_proposed_value.strip()
                and update_allowed
                and contract_type_allowed
                and not validation_blocking
                and changed
            )
            sponsor_locality_repair = bool(
                field.form_type == FormType.FORM_5500
                and field.mapped_rule_key == "form_5500_part_i_1f_plan_sponsor_address"
                and field.source_document_type == DocumentType.PLAN_WORKSHEET
                and field.status == ExtractedFieldStatus.MATCHED
                and not _reviewer_owned(field)
                and sponsor_locality_component_repair(extracted_proposed_value, current_values)
            )
            automatic_address = field.mapped_rule_key in AUTOMATIC_ADDRESS_RULES and not _reviewer_owned(field)
            if (automatic_address and extracted_proposed_value.strip()
                    and (validation_blocking or not usable_automatic_address(extracted_proposed_value, current_values))):
                decision = FTWFieldDecision.KEEP_CURRENT if current_value.strip() else FTWFieldDecision.SKIP_EMPTY
                changed = update_included = validation_blocking = False
                proposed_value = current_value
                validation_status = 'SKIPPED'
                decision_reason = 'Extracted address is incomplete or unusable; the current address is preserved and other updates may continue.'
                validation_message = decision_reason
            elif validation_blocking:
                decision = FTWFieldDecision.BLOCKED
                decision_reason = validation_message or "The value cannot be sent safely to FT Williams."
            elif validation_status == "UNSUPPORTED":
                # Retain the extraction for inspection, but there is no outbound
                # field to approve. Real validation failures above remain holds.
                changed = False
                decision = FTWFieldDecision.NO_CHANGE
                decision_reason = "This informational field is excluded from FT Williams updates and requires no approval."
            elif not contract_type_allowed:
                decision = FTWFieldDecision.NO_CHANGE
                decision_reason = "The field does not apply to the selected Schedule A contract type."
            elif retains_matching_current:
                decision = FTWFieldDecision.NO_CHANGE
                decision_reason = (
                    "The source identifies the stored reporting name as acting on behalf of this legal carrier for the same EIN and contract; existing name retained without a write."
                    if verified_carrier_reporter else
                    "The source-supported EIN and contract agree and only generic legal wording differs; existing carrier name retained without a write."
                    if verified_carrier_shorthand else
                    "The existing FT Williams value already matches; no update or source approval is required."
                    if retained_matching_noop else
                    "The worksheet and FT Williams agree on the dates for the printed policy period. No update is required."
                    if tag in corroborated_dates else "The extracted value matches FT Williams and no update is required."
                )
            elif not extracted_proposed_value.strip():
                if current_value.strip():
                    decision = FTWFieldDecision.KEEP_CURRENT
                    decision_reason = (
                        "No source amount was extracted; the automatic zero is omitted and the current "
                        "FT Williams value is retained without a write."
                        if source_less_zero_default
                        else "Extraction is blank, so the current FT Williams value will be preserved."
                    )
                else:
                    decision = FTWFieldDecision.SKIP_EMPTY
                    decision_reason = (
                        "No source amount was extracted; the automatic zero is omitted and the empty "
                        "field is skipped without a write."
                        if source_less_zero_default
                        else "Extraction and FT Williams are both blank, so the field will be skipped."
                    )
            elif not changed:
                decision = FTWFieldDecision.NO_CHANGE
                decision_reason = "The extracted and current FT Williams values match."
            elif not update_included:
                decision = FTWFieldDecision.BLOCKED
                decision_reason = validation_message or update_exclusion_reason or "The field is not safe to update."
            elif automatic_address:
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = 'Customer policy: the valid extracted address updates automatically.'
            elif sponsor_locality_repair:
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = "The complete source address matches; repeated locality in the stored street components will be corrected without changing the address."
            elif tag == 'InsFailProvideInfoInd':
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = 'Customer policy: Question 11 is automatically set to No.'
            elif not current_value.strip() or invalid_current_value:
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = (
                    "The current FT Williams carrier is an invalid document header and will be replaced "
                    "with the valid extracted carrier."
                    if invalid_current_value
                    else "FT Williams is blank and the extracted value is valid."
                )
            elif field.status == ExtractedFieldStatus.EDITED:
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = "A reviewer confirmed the proposed FT Williams value."
            elif tag == "InsCarrierName" and source_verified_carrier_spelling(field, fields, current_values):
                decision = FTWFieldDecision.WILL_UPDATE
                decision_reason = "A source-verified spelling normalization matches the same EIN and contract."
            else:
                decision = FTWFieldDecision.CONFLICT
                decision_reason = "The extracted and current FT Williams values are different."
            if (
                compensation_is_represented_by_checkbox
                and str(field.mapped_rule_key or "") in checkbox_represented_rules
                and field.status != ExtractedFieldStatus.EDITED
            ):
                changed = False
                update_included = False
                update_exclusion_reason = (
                    "FT Williams' No commissions or fees paid checkbox already represents the sourced zero amounts."
                )
                validation_status = "VALID"
                validation_message = update_exclusion_reason
                validation_blocking = False
                decision = FTWFieldDecision.NO_CHANGE
                decision_reason = update_exclusion_reason
            comparison.append(
                FTWilliamsComparisonField(
                    shared_decision_id=field.shared_decision_id,
                    shared_decision_version=field.shared_decision_version,
                    decision_policy_version=POLICY_VERSION,
                    field_owner=field_owner(field),
                    selected_source=('SHARED_REVIEWER' if field.shared_decision_id else 'REVIEWER' if field.status == ExtractedFieldStatus.EDITED or field.keep_current_context else
                                     field.selected_source or getattr(field.source_document_type, 'value', None)),
                    blocking_category=('CONFLICT' if decision == FTWFieldDecision.CONFLICT else
                                       'TECHNICAL' if decision == FTWFieldDecision.BLOCKED else None),
                    field_id=field.id,
                    rule_key=field.mapped_rule_key,
                    label=field.mapped_label or field.source_field_name,
                    form_type=field.form_type,
                    source_document_type=field.source_document_type,
                    ftw_tag=tag,
                    current_value=current_value,
                    extracted_value="" if skip_extracted_default else (field.proposed_value if field.selected_source == 'SCHEDULE_A' and field.status != ExtractedFieldStatus.EDITED else field.value),
                    proposed_value=proposed_value,
                    confidence=field.confidence,
                    priority=field.priority,
                    extraction_status=field.status,
                    changed=changed,
                    update_included=update_included,
                    update_exclusion_reason=update_exclusion_reason,
                    validation_status=validation_status,
                    validation_message=validation_message,
                    validation_expected_format=validation_expected_format,
                    validation_normalized_value=validation_normalized_value,
                    validation_blocking=validation_blocking,
                    decision=decision,
                    decision_reason=decision_reason,
                    processing_warnings=list(dict.fromkeys([*field.processing_warnings, *scalar_warnings])),
                )
            )
        self._mark_structured_broker_comparisons(comparison, [])
        return comparison

    def _safe_update_fields(
        self,
        fields: list[ExtractedField],
        form_type: FormType,
        current_values: dict[str, str],
        *,
        schedule_update_blocked: bool = False,
        has_structured_schedule_a_brokers: bool = False,
    ) -> list[ExtractedField]:
        safe_fields: list[ExtractedField] = []
        from app.services.single_value_policy import restore_single_value_proposal, scalar_issues
        from app.services.schedule_a_scalar_context import normalize_money_proposal
        for field in fields:
            restore_single_value_proposal(field)
            normalize_money_proposal(field)
            if field.status == ExtractedFieldStatus.LOW_CONFIDENCE and scalar_issues(field)[0]:
                continue
            if field.form_type != form_type:
                continue
            if _is_source_less_zero_default(field):
                continue
            if not resolve_ftw_update_tag(field):
                continue
            try:
                self._validated_field_value(field)
            except FTWPayloadValidationError:
                continue
            if form_type != FormType.SCHEDULE_A:
                if self._unsafe_form_5500_field_reason(field, current_values):
                    continue
                safe_fields.append(field)
                continue
            if schedule_update_blocked:
                continue
            if self._orphaned_organization_code_default(field, fields):
                continue
            if self._is_schedule_a_broker_flat_field(field):
                continue
            if self._unsafe_schedule_a_field_reason(field, fields, current_values):
                continue
            safe_fields.append(field)
        return safe_fields

    @staticmethod
    def _field_expected_format(field: ExtractedField, update_tag: str) -> str:
        if field.mapped_rule_key == "form_5500_part_i_1f_plan_sponsor_address":
            return "Street, city, two-letter state, and 5- or 9-digit ZIP"
        if field.mapped_rule_key in {
            "form_5500_part_ii_9_plan_funding_arrangement",
            "form_5500_part_ii_10a_plan_benefit_arrangement",
        }:
            return "One or more supported FT Williams arrangement choices"
        return ftw_expected_format(update_tag)

    @staticmethod
    def _validated_field_value(field: ExtractedField) -> str:
        update_tag = resolve_ftw_update_tag(field)
        if not update_tag:
            return ""
        if field.mapped_rule_key in {
            "form_5500_part_i_1f_plan_sponsor_address",
            "form_5500_part_ii_9_plan_funding_arrangement",
            "form_5500_part_ii_10a_plan_benefit_arrangement",
        }:
            update_values_for_form([field], field.form_type)
            return str(field.proposed_value or "").strip()
        return normalize_ftw_update_value(field.form_type, update_tag, field.proposed_value)

    @staticmethod
    def _unsafe_form_5500_field_reason(
        field: ExtractedField,
        current_values: dict[str, str],
    ) -> str | None:
        if str(field.mapped_rule_key or "") != "form_5500_part_i_2a_plan_administrator_name":
            return None
        if str(current_values.get("AdminNameSameAsPlanSponsInd") or "").strip() != "1":
            return None
        sponsor_name = str(current_values.get("SDName") or "").strip()
        proposed_name = str(field.proposed_value or "").strip()
        if not sponsor_name or not proposed_name:
            return None
        if not values_meaningfully_different(sponsor_name, proposed_name, tag="ADMINName"):
            return None
        return (
            "Changing the administrator from the plan sponsor requires the complete FT Williams "
            "administrator contact block, including a phone number. This filing only provides the name."
        )

    def _is_schedule_a_broker_flat_field(self, field: ExtractedField) -> bool:
        return field_owner(field) == 'BROKERS'

    def _mark_structured_broker_comparisons(self, comparisons: list[FTWilliamsComparisonField], rows: list, *, roster=None) -> None:
        for comparison in comparisons:
            if field_owner(comparison) == 'BROKERS':
                comparison.field_owner = 'BROKERS'
                comparison.blocking_category = None
                comparison.update_included = False
                comparison.update_exclusion_reason = 'Managed in the Schedule A broker rows; no duplicate scalar write.'
                comparison.validation_status = "VALID"
                comparison.validation_message = comparison.update_exclusion_reason
                comparison.validation_blocking = False
                comparison.changed = False
                comparison.decision = FTWFieldDecision.NO_CHANGE
                comparison.decision_reason = comparison.update_exclusion_reason

    def _normalized_schedule_a_broker_rows(self, rows) -> list:
        normalized: list[ScheduleABrokerRow] = []
        for row in rows or []:
            if isinstance(row, ScheduleABrokerRow):
                normalized.append(row.model_copy(deep=True))
            elif isinstance(row, dict):
                normalized.append(ScheduleABrokerRow.model_validate(row))
        # Extraction already removes parser duplicates. Rows reaching the review
        # workspace are reviewer-controlled records, so preserve their order and
        # exact values even when two recipients share the same name/address.
        from app.services.broker_address_policy import apply_address_policy
        return apply_address_policy(normalize_broker_payment_purposes(default_blank_broker_values(default_blank_organization_codes(normalized))))

    @staticmethod
    def _apply_legacy_broker_field_edits(rows, fields):
        """Route usable scalar extraction and edits through the structured owner.

        Never allocate an old aggregate scalar to one of several recipients.
        Such historical choices remain stored in their original field records.
        """
        attributes = {
            'schedule_a_part_i_3a_name_of_agent_broker_person': 'name',
            'schedule_a_part_i_3b_amount_of_commissions': 'commission_total',
            'schedule_a_part_i_3c_amount_of_fees': 'fee_total',
            'schedule_a_part_i_3d_purpose': 'purpose',
            'schedule_a_part_i_3e_organizational_code': 'organization_code',
        }
        if not rows:
            available = {attributes[f.mapped_rule_key]: f for f in fields
                         if f.mapped_rule_key in attributes and f.priority != FieldPriority.IGNORE
                         and f.status not in {ExtractedFieldStatus.MISSING, ExtractedFieldStatus.UNMAPPED}
                         and not _is_source_less_zero_default(f)}
            values = {attr: str(f.proposed_value or f.value or '').strip() for attr, f in available.items()}
            if not values.get('name') or not any(values.get(attr) for attr in ('commission_total', 'fee_total')):
                return rows
            name = available['name']
            rows = [ScheduleABrokerRow(**values, source_page=name.page, confidence=name.confidence,
                evidence=[SourceEvidence(page=f.page, source_text=f.source_text) for f in available.values()
                          if f.page is not None or f.source_text])]
        if len(rows) != 1 or any(v.validator.startswith('reviewer_') and v.status == 'PASS' for v in rows[0].validation_results):
            return rows
        edits = {attributes[f.mapped_rule_key]: f.proposed_value for f in fields
                 if f.mapped_rule_key in attributes and f.status == ExtractedFieldStatus.EDITED
                 and str(f.proposed_value or '').strip() and not f.keep_current_context}
        return [rows[0].model_copy(update=edits)] if edits else rows

    def _resolve_schedule_a_brokers(
        self,
        rows: list,
        records: list[dict],
        ftw_seq_no: object,
        previous_matches: list[ScheduleABrokerMatch],
        *,
        create_new: bool,
        broker_roster=None,
    ) -> tuple[list[ScheduleABrokerMatch], list[ScheduleABrokerRow | None]]:
        extracted_rows = [
            row if isinstance(row, ScheduleABrokerRow) else ScheduleABrokerRow.model_validate(row)
            for row in rows or []
        ]
        if not extracted_rows:
            return [], []
        sequence = str(ftw_seq_no or "").strip()
        selected_record = next(
            (
                record for record in records or []
                if sequence and str(record.get("ftw_seq_no") or "").strip() == sequence
            ),
            None,
        )
        current_rows = [] if create_new else current_schedule_a_broker_rows(selected_record)
        if broker_roster is not None and broker_roster.write_strategy == 'MERGE':
            from app.services.automatic_broker_merge import merge_brokers
            matches, merged, actions = merge_brokers(extracted_rows, current_rows, previous_matches)
            broker_roster.merge_actions = actions
            broker_roster.reasons = [a['reason'] for a in actions if a['action'] == 'SKIPPED']
            return matches, merged
        if self._can_replace_broker_roster(extracted_rows, records, sequence, broker_roster):
            # A complete source list replaces the roster. Old-row identity and
            # old match decisions cannot change or block the current recipients.
            return ([ScheduleABrokerMatch(extracted_index=i, status="VERIFIED_REPLACEMENT", resolved=True,
                reason="Verified complete source roster; replaces the selected Schedule A broker list.")
                for i in range(len(extracted_rows))],
                [row.model_copy(deep=True) for row in extracted_rows if broker_row_has_payment(row)])
        decisions: dict[int, dict[str, object]] = {}
        for match in previous_matches or []:
            if match.status == "CONFIRMED_NEW":
                decisions[match.extracted_index] = {"create_new": True}
            elif match.status == "CONFIRMED" and match.ftw_index is not None:
                decisions[match.extracted_index] = {"ftw_index": match.ftw_index}
        if create_new:
            # A newly created Schedule A has no existing broker rows. Let the
            # matcher classify each unmatched source recipient as AUTO_NEW;
            # there is no reviewer decision to preserve or manufacture.
            decisions = {}
        matches = match_schedule_a_brokers(extracted_rows, current_rows, decisions=decisions)
        if not all(match.resolved for match in matches):
            return matches, []
        replace_roster = self._can_replace_broker_roster(extracted_rows, records, sequence, broker_roster)
        resolved = resolved_schedule_a_broker_rows(extracted_rows, current_rows, matches,
            source_roster_complete=replace_roster)
        if replace_roster:
            # Only a source-attested roster may remove prior-year recipients.
            # Unknown/incomplete sources keep the existing positional overrides.
            resolved = [row for row in resolved if row is not None and broker_row_has_payment(row)]
        return matches, resolved

    @staticmethod
    def _can_replace_broker_roster(rows, records, sequence, broker_roster=None) -> bool:
        if isinstance(broker_roster, dict):
            broker_roster = ScheduleABrokerRosterReview.model_validate(broker_roster)
        if broker_roster is not None and broker_roster.mode != 'REPLACE':
            return False
        if not broker_roster_is_complete(rows, broker_roster):
            return False
        try:
            schedule_a_broker_update_values([row for row in rows if broker_row_has_payment(row)], require_complete=True)
        except FTWPayloadValidationError:
            return False
        record = next((record for record in records if str(record.get("ftw_seq_no") or "") == str(sequence or "")), None)
        for current in current_schedule_a_broker_rows(record):
            for tag, value in current.items():
                if not str(value or "").strip():
                    continue
                if re.fullmatch(r"ForeignAddy(?:XX|\d{1,2})", tag) and str(value) == "0":
                    continue
                if not re.fullmatch(r"(?:Name|AddressLine1|AddressLine2|City|State|ZipCode|CommPdAmt|FeesPdAmt|FeesPdText|Code)(?:XX|\d{1,2})", tag):
                    # Do not discard foreign-address or newer vendor fields
                    # that the current source roster cannot represent.
                    return False
        return True

    def _same_schedule_a_selection(self, previous: dict | None, current: dict | None) -> bool:
        if bool((previous or {}).get("create_new")) != bool((current or {}).get("create_new")):
            return False
        return str((previous or {}).get("ftw_seq_no") or "").strip() == str(
            (current or {}).get("ftw_seq_no") or ""
        ).strip()

    def _normalized_schedule_a_worksheet_summaries(self, rows) -> list:
        normalized = []
        for row in rows or []:
            if hasattr(row, "model_dump"):
                normalized.append(row)
            elif isinstance(row, dict):
                normalized.append(row)
        return normalized

    def _fields_with_plan_worksheet_identity(self, fields: list[ExtractedField], summaries: list) -> list[ExtractedField]:
        """Keep Schedule A identity; worksheets never replace a present source value."""
        return apply_schedule_a_source_priority(self._fields_with_canonical_carrier_legal_name(fields))

    def _fields_with_canonical_carrier_legal_name(
        self,
        fields: list[ExtractedField],
    ) -> list[ExtractedField]:
        """Remove clearly labelled trade-name tails from the outbound value.

        The original extracted value remains immutable evidence. FT Williams'
        contract requires the legal carrier only, while carrier documents
        often append ``and affiliates`` or ``dba <brand>``. Those tails are
        explicitly non-legal identity text, so removing them is deterministic
        and avoids manufacturing a reviewer decision for an unambiguous name.
        """

        updated: list[ExtractedField] = []
        for field in fields:
            if field.mapped_rule_key != "schedule_a_part_i_1a_name_of_insurance_company":
                updated.append(field)
                continue
            if field.status == ExtractedFieldStatus.EDITED or field.keep_current_context:
                updated.append(field)
                continue
            if field.status == ExtractedFieldStatus.LOW_CONFIDENCE and not str(field.proposed_value or "").strip():
                # Cleanup is not approval: keep an explicit extraction/source
                # hold withheld instead of reactivating its visible raw value.
                updated.append(field)
                continue
            proposed = str(field.proposed_value or field.value or "").strip()
            canonical = canonical_carrier_legal_name(proposed)
            if not canonical or canonical == proposed:
                updated.append(field)
                continue
            updated.append(
                field.model_copy(
                    update={
                        "proposed_value": canonical,
                        "confidence": max(float(field.confidence or 0), 0.98),
                        "status": ExtractedFieldStatus.MATCHED,
                        "status_reason": "Removed a labelled carrier alias from the FT Williams legal-name value.",
                        "updated_at": datetime.utcnow(),
                    }
                )
            )
        return updated

    def _mark_plan_worksheet_conflicts(
        self, comparisons: list[FTWilliamsComparisonField], fields: list[ExtractedField],
        summaries: list, *, verified_source_sha256: str | None = None,
    ) -> None:
        """Schedule A wins worksheet disagreements; FTW comparisons stay intact."""
        summary = self._matching_plan_worksheet_summary(fields, summaries)
        if not summary:
            return
        checks = (
            ('schedule_a_part_i_1a_name_of_insurance_company', 'carrier_name', self._carrier_identity_key),
            ('schedule_a_part_i_1d_contract_policy_number', 'account_number', self._normalize_contract),
            ('schedule_a_part_i_1f_policy_year_beginning_date', 'period_begin', normalize_compare_value),
            ('schedule_a_part_i_1g_policy_year_ending_date', 'period_end', normalize_compare_value),
        )
        by_key = {c.rule_key: c for c in comparisons}
        for key, attr, normalize in checks:
            source = self._field_value_by_rule(fields, key)
            worksheet = str(self._summary_attr(summary, attr) or '').strip()
            comparison = by_key.get(key)
            if not comparison or not source or not worksheet or normalize(source) == normalize(worksheet):
                continue
            warning = f'Schedule A value ({source}) takes priority over worksheet value ({worksheet}); worksheet difference does not require approval.'
            comparison.processing_warnings = list(dict.fromkeys([*comparison.processing_warnings, warning]))
            comparison.selected_source = 'SCHEDULE_A'

    @staticmethod
    def _complete_roster_source_sha256(rows,roster):
        if (not roster or not getattr(roster,'source_sha256',None)
                or any(not isinstance(row,ScheduleABrokerRow) for row in rows or [])):
            return None
        return getattr(roster,'source_sha256',None) if broker_roster_is_complete(rows,roster) else None

    def _verified_separate_source_policy(self,fields,comparisons,summary,source_sha256):
        """Do not turn a carrier-only neighbor into a new policy's authority.

        This does not choose a destination, approve a field or suppress an FTW
        conflict. A different existing policy, near policy, different year or
        unverified source continues through the ordinary worksheet checks.
        The verified source policy must remain unrelated to the neighboring
        worksheet row after it has been created and queried back from FTW.
        """
        if not re.fullmatch(r'[a-f0-9]{64}',str(source_sha256 or '')):return False
        keys=['1a_name_of_insurance_company','1b_insurance_carrier_ein','1d_contract_policy_number',
            '1f_policy_year_beginning_date','1g_policy_year_ending_date']
        selected=[]
        for key in keys:
            matches=[f for f in fields if f.mapped_rule_key=='schedule_a_part_i_'+key]
            if len(matches)!=1:return False
            field=matches[0]
            from app.services.schedule_a_source_verification import _reviewer_owned
            if (field.form_type!=FormType.SCHEDULE_A or field.source_document_type!=DocumentType.SCHEDULE_A
                    or field.status!=ExtractedFieldStatus.MATCHED or field.proposed_value!=field.value
                    or not field.value.strip() or _reviewer_owned(field)
                    or any(v.status=='ERROR' for v in field.validation_results)):return False
            selected.append(field)
        carrier,ein,policy,begin,end=selected
        comparison=next((c for c in comparisons if c.rule_key==policy.mapped_rule_key),None)
        if comparison is None:return False
        current=self._normalize_contract(comparison.current_value or '')
        if current and current!=self._normalize_contract(policy.value):return False
        reference=str(self._summary_attr(summary,'account_number') or '').strip()
        if not reference or re.search(r'[/,;]',reference):return False
        first,second=self._normalize_contract(policy.value),self._normalize_contract(reference)
        if (not first or not second or first==second or first==self._normalize_contract(ein.value)
                or abs(len(first)-len(second))==1 and (first.startswith(second) or second.startswith(first))):return False
        if self._carrier_identity_key(carrier.value)!=self._carrier_identity_key(self._summary_attr(summary,'carrier_name')):return False
        if not all(self._same_date(f.value,self._summary_attr(summary,key)) for f,key in [(begin,'period_begin'),(end,'period_end')]):return False
        proofs=[v for v in policy.validation_results if v.validator=='complete_native_policy_identity' and v.status=='PASS']
        if len(proofs)!=1:return False
        try:proof=json.loads(proofs[0].normalized_value or '')
        except (ValueError,TypeError):return False
        return (isinstance(proof,dict) and proof.get('kind')=='complete_annual_report'
            and proof.get('source_sha256')==source_sha256
            and self._normalize_contract(proof.get('contract'))==first
            and self._normalize_ein_digits(proof.get('ein'))==self._normalize_ein_digits(ein.value)
            and isinstance(proof.get('period'),list) and len(proof['period'])==2
            and all(self._same_date(f.value,value) for f,value in zip((begin,end),proof['period'])))

    def _matching_plan_worksheet_summary(self, fields: list[ExtractedField], summaries: list):
        worksheet_rows = [
            summary
            for summary in summaries or []
            if "plan worksheet" in str(self._summary_attr(summary, "source") or "").lower()
        ]
        if not worksheet_rows:
            return None
        extracted_policy = self._field_value_by_rule(
            fields,
            "schedule_a_part_i_1d_contract_policy_number",
        )
        policy_key = self._normalize_contract(extracted_policy)
        if policy_key:
            policy_matches = [
                summary
                for summary in worksheet_rows
                if self._worksheet_policy_values_match(
                    extracted_policy,
                    self._summary_attr(summary, "account_number"),
                )
            ]
            if len(policy_matches) == 1:
                return policy_matches[0]
            if len(policy_matches) > 1:
                benefit_hint = self._contract_benefit_hint(extracted_policy)
                coverage_needles = {
                    "DentalInd": ("dental",),
                    "HealthInd": ("health", "medical", "ppo", "rx"),
                }.get(benefit_hint, ())
                coverage_matches = [
                    summary
                    for summary in policy_matches
                    if any(
                        needle in str(self._summary_attr(summary, "coverage") or "").casefold()
                        for needle in coverage_needles
                    )
                ]
                if len(coverage_matches) == 1:
                    return coverage_matches[0]
            # Some carrier reports append a one-character group suffix that
            # the plan worksheet omits (for example 922556G vs 922556). When
            # exactly one worksheet row is that near-match, pair the records
            # so the normal conflict marker can surface the discrepancy.
            near_policy_matches = [
                summary
                for summary in worksheet_rows
                if (
                    (summary_key := self._normalize_contract(self._summary_attr(summary, "account_number")))
                    and abs(len(summary_key) - len(policy_key)) == 1
                    and (summary_key.startswith(policy_key) or policy_key.startswith(summary_key))
                )
            ]
            if len(near_policy_matches) == 1:
                return near_policy_matches[0]

        extracted_carrier = self._field_value_by_rule(
            fields,
            "schedule_a_part_i_1a_name_of_insurance_company",
        )
        carrier_key = self._carrier_identity_key(extracted_carrier)
        if not carrier_key:
            return None
        carrier_matches = [
            summary
            for summary in worksheet_rows
            if self._carrier_identity_key(self._summary_attr(summary, "carrier_name")) == carrier_key
        ]
        return carrier_matches[0] if len(carrier_matches) == 1 else None

    def _worksheet_policy_values_match(self, extracted: object, worksheet: object) -> bool:
        left = self._normalize_contract(extracted)
        right = self._normalize_contract(worksheet)
        if left and right and left == right:
            return True
        return self._grouped_contract_matches_various(extracted, worksheet)

    @staticmethod
    def _identity_key(value: object) -> str:
        return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())

    @classmethod
    def _carrier_identity_key(cls, value: object) -> str:
        text = re.sub(
            r"\b(?:(?:AND\s+)?AFFILIATES?|D/?B/?A|A/?K/?A|FORMERLY)\b.*$",
            "",
            str(value or "").upper(),
        )
        text = re.sub(r"[\(\[\{].*$", "", text).strip()
        return cls._identity_key(text)

    def _broker_rows_for_schedule_desc(
        self,
        rows: list,
        schedule_desc: object,
        contract_number: object = None,
    ) -> list:
        contract_key = self._standard_schedule_desc_key(str(contract_number or ""))
        if contract_key:
            contract_matches = []
            for row in rows:
                money_rows = [
                    *(self._summary_attr(row, "commission_rows") or []),
                    *(self._summary_attr(row, "fee_rows") or []),
                ]
                coverage_keys = {
                    self._standard_schedule_desc_key(
                        str(self._summary_attr(money_row, "coverage") or "")
                    )
                    for money_row in money_rows
                    if self._summary_attr(money_row, "coverage")
                }
                if contract_key in coverage_keys:
                    contract_matches.append(row)
            if contract_matches:
                return contract_matches
        desc_key = self._standard_schedule_desc_key(str(schedule_desc or ""))
        if not desc_key:
            return rows
        matched = []
        for row in rows:
            money_rows = [
                *(self._summary_attr(row, "commission_rows") or []),
                *(self._summary_attr(row, "fee_rows") or []),
            ]
            coverage_keys = {
                self._standard_schedule_desc_key(
                    str(self._summary_attr(money_row, "coverage") or "")
                )
                for money_row in money_rows
                if self._summary_attr(money_row, "coverage")
            }
            if desc_key in coverage_keys:
                matched.append(row)
        return matched or rows

    def _fields_with_schedule_a_summary_override(
        self,
        fields: list[ExtractedField],
        summaries: list,
        schedule_desc: object,
    ) -> list[ExtractedField]:
        summary = self._matching_standard_schedule_a_summary(summaries, schedule_desc) or self._matching_united_omaha_schedule_a_summary(summaries, schedule_desc)
        if not summary:
            return fields
        replacements = self._standard_schedule_a_summary_values(summary)
        if not replacements:
            return fields

        now = datetime.utcnow()
        updated: list[ExtractedField] = []
        for field in fields:
            if field.form_type != FormType.SCHEDULE_A or field.mapped_label not in replacements:
                updated.append(field)
                continue
            value = str(replacements.get(field.mapped_label) or "").strip()
            if not value:
                updated.append(field)
                continue
            updated.append(
                field.model_copy(
                    update={
                        "value": value,
                        "proposed_value": value,
                        "confidence": max(float(field.confidence or 0), 0.98),
                        "status": ExtractedFieldStatus.MATCHED,
                        "status_reason": "Matched to selected Schedule A benefit section.",
                        "source_text": f"{self._summary_attr(summary, 'source') or 'Schedule A'} {self._summary_attr(summary, 'coverage') or ''} {self._summary_attr(summary, 'account_number') or ''}".strip(),
                        "updated_at": now,
                    }
                )
            )
        return updated

    def _fields_with_confirmed_various_bundle(
        self,
        fields: list[ExtractedField],
        summaries: list,
        schedule_a_current: dict[str, str],
    ) -> list[ExtractedField]:
        """Resolve an EyeMed multi-policy bundle only with two external confirmations.

        EyeMed reports separate source contracts, while some plans intentionally
        keep one aggregate Vision Schedule A in FT Williams.  The aggregate is
        automatic only when both the Plan Worksheet and the selected current
        FTW record explicitly say VARIOUS.
        """
        current_contract = (
            schedule_a_current.get("InsContractNum")
            or schedule_a_current.get("INS_CONTRACT_NUM")
            or ""
        )
        if self._contract_text(current_contract) != "VARIOUS":
            return fields
        worksheet_confirms = any(
            "plan worksheet" in str(self._summary_attr(summary, "source") or "").casefold()
            and self._contract_text(self._summary_attr(summary, "account_number")) == "VARIOUS"
            and "vision" in str(self._summary_attr(summary, "coverage") or "").casefold()
            for summary in summaries or []
        )
        eyemed = next(
            (
                summary for summary in summaries or []
                if "eyemed" in str(self._summary_attr(summary, "source") or "").casefold()
                and re.search(r"[/,;]", str(self._summary_attr(summary, "account_number") or ""))
            ),
            None,
        )
        if not worksheet_confirms or not eyemed:
            return fields

        summary_values = {
            str(self._summary_attr(item, "label") or ""): str(self._summary_attr(item, "value") or "").strip()
            for item in (self._summary_attr(eyemed, "values") or [])
        }
        replacements = {
            "1a. Name of Insurance Company": str(self._summary_attr(eyemed, "carrier_name") or "").strip(),
            "1b. Insurance Carrier EIN": str(self._summary_attr(eyemed, "ein") or "").strip(),
            "1c. NAIC Code": str(self._summary_attr(eyemed, "naic_code") or "").strip(),
            "1d. Contract/Policy Number": str(self._summary_attr(eyemed, "account_number") or "").strip(),
            "1e. Persons Covered (End of Policy Year)": summary_values.get("Persons covered", ""),
            "1f. Policy Year Beginning Date": str(self._summary_attr(eyemed, "period_begin") or "").strip(),
            "1g. Policy Year Ending Date": str(self._summary_attr(eyemed, "period_end") or "").strip(),
            "3b. Amount of Commissions": summary_values.get("Broker payment total", ""),
            "10a. Total premiums or subscription charges paid to carrier": summary_values.get("Total nonexperience premium", ""),
        }
        now = datetime.utcnow()
        updated: list[ExtractedField] = []
        for field in fields:
            expected = replacements.get(str(field.mapped_label or ""))
            actual = str(field.proposed_value or field.value or "").strip()
            if not expected or not actual:
                updated.append(field)
                continue
            same_value = (
                self._worksheet_policy_values_match(actual, expected)
                if str(field.mapped_rule_key or "").endswith("contract_policy_number")
                else normalize_compare_value(actual) == normalize_compare_value(expected)
            )
            if not same_value:
                updated.append(field)
                continue
            updated.append(
                field.model_copy(
                    update={
                        "confidence": max(float(field.confidence or 0), 0.98),
                        "status": ExtractedFieldStatus.MATCHED,
                        "status_reason": (
                            "EyeMed aggregate confirmed by both the Plan Worksheet and "
                            "the selected FT Williams VARIOUS record."
                        ),
                        "updated_at": now,
                    }
                )
            )
        return updated

    def _matching_standard_schedule_a_summary(self, summaries: list, schedule_desc: object):
        standard_summaries = [
            summary
            for summary in summaries or []
            if "standard" in str(self._summary_attr(summary, "source") or "").lower()
        ]
        if not standard_summaries:
            return None
        desc_key = self._standard_schedule_desc_key(str(schedule_desc or ""))
        if not desc_key and len(standard_summaries) == 1:
            return standard_summaries[0]
        if not desc_key:
            return None
        for summary in standard_summaries:
            if self._standard_schedule_desc_key(str(self._summary_attr(summary, "coverage") or "")) == desc_key:
                return summary
        return None

    def _matching_united_omaha_schedule_a_summary(self, summaries: list, schedule_desc: object):
        omaha_summaries = [
            summary
            for summary in summaries or []
            if "united of omaha" in str(self._summary_attr(summary, "source") or "").lower()
        ]
        if not omaha_summaries:
            return None
        desc_key = self._united_omaha_schedule_desc_key(str(schedule_desc or ""))
        if not desc_key and len(omaha_summaries) == 1:
            return omaha_summaries[0]
        if not desc_key:
            return None
        for summary in omaha_summaries:
            coverage_key = self._united_omaha_schedule_desc_key(str(self._summary_attr(summary, "coverage") or ""))
            account_key = self._united_omaha_schedule_desc_key(str(self._summary_attr(summary, "account_number") or ""))
            if coverage_key == desc_key or account_key == desc_key:
                return summary
        return None

    def _standard_schedule_a_summary_values(self, summary) -> dict[str, str]:
        values_by_label: dict[str, str] = {}
        for value in self._summary_attr(summary, "values") or []:
            label = self._summary_attr(value, "label")
            val = self._summary_attr(value, "value")
            if label and val is not None:
                values_by_label[str(label)] = str(val)
        return {
            "1a. Name of Insurance Company": self._summary_attr(summary, "carrier_name"),
            "1b. Insurance Carrier EIN": self._summary_attr(summary, "ein"),
            "1c. NAIC Code": self._summary_attr(summary, "naic_code"),
            "1d. Contract/Policy Number": self._summary_attr(summary, "account_number"),
            "1e. Persons Covered (End of Policy Year)": values_by_label.get("Persons covered"),
            "1f. Policy Year Beginning Date": self._summary_attr(summary, "period_begin"),
            "1g. Policy Year Ending Date": self._summary_attr(summary, "period_end"),
            "3a. Name of Agent/Broker/Person": values_by_label.get("Broker name"),
            "3b. Amount of Commissions": values_by_label.get("3b. Amount of Commissions"),
            "3c. Amount of Fees": values_by_label.get("3c. Amount of Fees"),
            "3d. Purpose": values_by_label.get("3d. Purpose"),
            "3e. Organizational Code": values_by_label.get("3e. Organizational Code"),
            "10a. Total premiums or subscription charges paid to carrier": values_by_label.get("10a. Total premiums or subscription charges paid to carrier"),
            "9a. Premiums: (1) Amount Received": values_by_label.get("9a. Premiums: (1) Amount Received"),
            "9a(2). Increase (decrease) in amount due but unpaid": values_by_label.get("9a(2). Increase (decrease) in amount due but unpaid"),
            "9a(3). Increase (decrease) in unearned premium reserve": values_by_label.get("9a(3). Increase (decrease) in unearned premium reserve"),
            "9a(4). Earned ((1) + (2) - (3))": values_by_label.get("9a(4). Earned ((1) + (2) - (3))"),
            "9b(1). Benefit Charges (1) Claims paid": values_by_label.get("9b(1). Benefit Charges (1) Claims paid"),
            "9b(2). Increase (decrease) in claim reserves": values_by_label.get("9b(2). Increase (decrease) in claim reserves"),
            "9b(3). Incurred claims (add(1) and (2))": values_by_label.get("9b(3). Incurred claims (add(1) and (2))"),
            "9b(4). Claims Charged": values_by_label.get("9b(4). Claims Charged"),
            "9c(1)(A). Commissions": values_by_label.get("9c(1)(A). Commissions"),
            "9c(1)(B). Administrative service or other fees": values_by_label.get("9c(1)(B). Administrative service or other fees"),
            "9c(1)(C). Other Specific acquisition costs": values_by_label.get("9c(1)(C). Other Specific acquisition costs"),
            "9c(1)(D). Other expenses": values_by_label.get("9c(1)(D). Other expenses"),
            "9c(1)(E). Taxes": values_by_label.get("9c(1)(E). Taxes"),
            "9c(1)(F). Charges for risks or other contingencies": values_by_label.get("9c(1)(F). Charges for risks or other contingencies"),
            "9c(1)(G). Other retention charges": values_by_label.get("9c(1)(G). Other retention charges"),
            "9c(1)(H). Total retention": values_by_label.get("9c(1)(H). Total retention"),
            "9c(2). Dividends or retroactive rate refunds": values_by_label.get("9c(2). Dividends or retroactive rate refunds"),
            "9d(1). Status of policyholder reserves at end of year: (1) Amount held to provide benefits after retirement": values_by_label.get(
                "9d(1). Status of policyholder reserves at end of year: (1) Amount held to provide benefits after retirement"
            ),
            "9d(2). Claim reserves": values_by_label.get("9d(2). Claim reserves"),
            "9d(3). Other reserves": values_by_label.get("9d(3). Other reserves"),
            "9e. Dividends or retroactive rate refunds due": values_by_label.get("9e. Dividends or retroactive rate refunds due"),
        }

    def _summary_attr(self, value, key: str):
        if isinstance(value, dict):
            return value.get(key)
        return getattr(value, key, None)

    def _standard_schedule_desc_key(self, value: str) -> str:
        key = re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())
        if key in {"LTD", "LONGTERMDISABILITY"} or "LTD" in key or "LONGTERMDISABILITY" in key:
            return "LTD"
        if "DENTAL" in key:
            return "DENTAL"
        if "VISION" in key:
            return "VISION"
        if "LIFE" in key:
            return "LIFE"
        return key

    def _united_omaha_schedule_desc_key(self, value: str) -> str:
        key = re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())
        raw = str(value or "").upper()
        if "LONGTERMDISABILITY" in key or "LTD" in key:
            return "LTD"
        if "SHORTTERMDISABILITY" in key or "STD" in key:
            return "STD"
        if "LIFE" in key:
            return "LIFE"
        if "ADANDD" in key or "ADAD" in key or "AD&D" in raw or "ACCIDENT" in key:
            return "AD&D"
        return key

    def _schedule_a_update_block_reason(self, fields: list[ExtractedField], schedule_a_current: dict[str, str]) -> str | None:
        if not schedule_a_current:
            return None
        worksheet_begin = self._field_value_by_rule(fields, "form_5500_part_i_6_plan_year_beginning_date")
        worksheet_end = self._field_value_by_rule(fields, "form_5500_part_i_7_plan_year_ending_date")
        current_begin = schedule_a_current.get("PlanYearBeginDate")
        current_end = schedule_a_current.get("PlanYearEndDate")
        if worksheet_begin and current_begin and not self._same_date(worksheet_begin, current_begin):
            return "Schedule A updates blocked: FTW Schedule A plan year does not match the Plan Worksheet year."
        if worksheet_end and current_end and not self._same_date(worksheet_end, current_end):
            return "Schedule A updates blocked: FTW Schedule A plan year does not match the Plan Worksheet year."
        return None

    def _plan_year_conflict(
        self,
        fields: list[ExtractedField],
        form_5500_current: dict[str, str],
        schedule_a_current: dict[str, str],
    ) -> dict | None:
        worksheet_begin = self._field_value_by_rule(fields, "form_5500_part_i_6_plan_year_beginning_date")
        worksheet_end = self._field_value_by_rule(fields, "form_5500_part_i_7_plan_year_ending_date")
        form_begin = form_5500_current.get("PlanYearBeginDate")
        form_end = form_5500_current.get("PlanYearEndDate")
        schedule_begin = schedule_a_current.get("PlanYearBeginDate")
        schedule_end = schedule_a_current.get("PlanYearEndDate")
        mismatched = any(
            left and right and not self._same_date(left, right)
            for left, right in (
                (worksheet_begin, form_begin),
                (worksheet_end, form_end),
                (worksheet_begin, schedule_begin),
                (worksheet_end, schedule_end),
            )
        )
        if not mismatched:
            return None
        return {
            "worksheet_begin": worksheet_begin,
            "worksheet_end": worksheet_end,
            "ftw_form_begin": form_begin,
            "ftw_form_end": form_end,
            "ftw_schedule_a_begin": schedule_begin,
            "ftw_schedule_a_end": schedule_end,
        }

    def _effective_plan_year_resolution(
        self,
        review: FTWilliamsReview | None,
        fields: list[ExtractedField],
        form_5500_current: dict[str, str],
        schedule_a_current: dict[str, str],
    ) -> FTWilliamsPlanYearResolution | None:
        if not review or not review.plan_year_resolution:
            return None
        begin = self._field_value_by_rule(fields, "form_5500_part_i_6_plan_year_beginning_date")
        end = self._field_value_by_rule(fields, "form_5500_part_i_7_plan_year_ending_date")
        if review.plan_year_resolution == FTWilliamsPlanYearResolution.USE_WORKSHEET:
            if (
                self._same_date(begin, review.plan_year_resolution_begin)
                and self._same_date(end, review.plan_year_resolution_end)
            ):
                return review.plan_year_resolution
            return None
        current_begin = form_5500_current.get("PlanYearBeginDate") or schedule_a_current.get("PlanYearBeginDate")
        current_end = form_5500_current.get("PlanYearEndDate") or schedule_a_current.get("PlanYearEndDate")
        if (
            self._same_date(begin, current_begin)
            and self._same_date(end, current_end)
            and self._same_date(review.plan_year_resolution_begin, current_begin)
            and self._same_date(review.plan_year_resolution_end, current_end)
        ):
            return review.plan_year_resolution
        return None

    def _form_5500_update_block_reason(self, fields: list[ExtractedField], form_5500_current: dict[str, str]) -> str | None:
        if not form_5500_current:
            return None
        worksheet_begin = self._field_value_by_rule(fields, "form_5500_part_i_6_plan_year_beginning_date")
        worksheet_end = self._field_value_by_rule(fields, "form_5500_part_i_7_plan_year_ending_date")
        current_begin = form_5500_current.get("PlanYearBeginDate")
        current_end = form_5500_current.get("PlanYearEndDate")
        if worksheet_begin and current_begin and not self._same_date(worksheet_begin, current_begin):
            return "Form 5500 updates blocked: FTW Form 5500 plan year does not match the Plan Worksheet year."
        if worksheet_end and current_end and not self._same_date(worksheet_end, current_end):
            return "Form 5500 updates blocked: FTW Form 5500 plan year does not match the Plan Worksheet year."
        return None

    def _orphaned_organization_code_default(self, field: ExtractedField, fields: list[ExtractedField]) -> bool:
        """Ignore a stored scalar default when its source recipient is absent."""
        return (
            field.form_type == FormType.SCHEDULE_A
            and field.mapped_rule_key == "schedule_a_part_i_3e_organizational_code"
            and field.status == ExtractedFieldStatus.MATCHED
            and field.source_text == DEFAULT_CODE_REASON
            and field.value.strip() == "3"
            and field.proposed_value.strip() in {"", "3"}
            and not has_broker_recipient_name(
                self._field_value_by_rule(fields, "schedule_a_part_i_3a_name_of_agent_broker_person")
            )
        )

    def _unsafe_schedule_a_field_reason(self, field: ExtractedField, fields: list[ExtractedField],
                                        current_values: dict[str, str]) -> str | None:
        """Formats are validated separately; differences belong to the decision engine.

        Legacy premium-delta, source-role and flat broker heuristics must not
        turn an otherwise valid ordinary value into a second approval gate.
        """
        return None

    def _field_value_by_rule(self, fields: list[ExtractedField], rule_key: str) -> str | None:
        field = next((item for item in fields if item.mapped_rule_key == rule_key), None)
        return self._value_for_field(field)

    @staticmethod
    def _schedule_a_plan_year_fields(fields: list[ExtractedField]) -> list[ExtractedField]:
        plan_year_rules = {
            "schedule_a_part_iv_4d_plan_year_beginning_date",
            "schedule_a_part_iv_4e_plan_year_ending_date",
        }
        return [field for field in fields if field.mapped_rule_key in plan_year_rules]

    def _same_date(self, left: str | None, right: str | None) -> bool:
        normalized_left = self._normalize_date_for_compare(left)
        normalized_right = self._normalize_date_for_compare(right)
        if normalized_left and normalized_right:
            return normalized_left == normalized_right
        return normalize_compare_value(left) == normalize_compare_value(right)

    def _normalize_date_for_compare(self, value: str | None) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        iso = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
        if iso:
            year, month, day = iso.groups()
            return f"{int(year):04d}{int(month):02d}{int(day):02d}"
        us = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", text)
        if us:
            month, day, year = us.groups()
            return f"{int(year):04d}{int(month):02d}{int(day):02d}"
        digits = re.sub(r"\D", "", text)
        return digits if len(digits) == 8 else ""

    def _money_number(self, value: str | None) -> float | None:
        text = str(value or "").strip().replace("$", "").replace(",", "")
        if not text:
            return None
        if text.startswith("(") and text.endswith(")"):
            text = f"-{text[1:-1]}"
        try:
            return float(text)
        except ValueError:
            return None

    def _text_overlaps(self, value: str | None, reference: str | None) -> bool:
        normalized_value = normalize_compare_value(value)
        normalized_reference = normalize_compare_value(reference)
        if not normalized_value or not normalized_reference:
            return False
        return normalized_value in normalized_reference or normalized_reference in normalized_value

    def _broker_name_contains_address(self, value: str | None) -> bool:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(text) > 80:
            return True
        upper = text.upper()
        address_tokens = [
            " ATTN:",
            " PO BOX ",
            " P.O. BOX ",
            " STREET",
            " ST ",
            " AVE",
            " BLVD",
            " ROAD",
            " RD ",
            " SUITE",
            " STE ",
            " PKWY",
        ]
        if any(token in f" {upper} " for token in address_tokens):
            return True
        return bool(re.search(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b", upper))

    def _should_build_update_payload(self, current_query_sent: bool, current_values: dict[str, str]) -> bool:
        if not current_query_sent:
            return True
        return bool(current_values)

    @staticmethod
    def _comparison_has_updates(
        fields: list[FTWilliamsComparisonField],
        form_type: FormType,
    ) -> bool:
        return any(
            field.form_type == form_type
            and field.changed
            and field.update_included
            for field in fields
        )

    def _prepare_selected_update(self, review: FTWilliamsReview, fields: list[ExtractedField],
                                 selected_field_ids: list[str], *, include_broker_updates: bool) -> None:
        """Build a manual partial update from the fresh vendor snapshot.

        Selection affects writes only; unresolved comparisons/broker decisions
        stay visible and stored. Never patch or send the cached whole preview.
        """
        selected = set(selected_field_ids)
        if not selected and not include_broker_updates:
            raise ValueError("Select at least one field from Will Update FTW or select broker changes before sending.")
        by_id = {field.id: field for field in fields if not is_retired_field(field)}
        if selected - by_id.keys():
            raise ValueError("A selected field no longer belongs to this filing. Refresh the page and select it again.")
        comparisons = {field.field_id: field for field in review.fields}
        chosen = []
        for field_id in selected:
            field = by_id[field_id]
            comparison = comparisons.get(field_id)
            if not comparison:
                raise ValueError(f"{field.mapped_label or field.source_field_name}: this field is not available for an FT Williams update.")
            if not comparison.changed:
                continue
            if comparison.decision == FTWFieldDecision.CONFLICT:
                raise ValueError(f"{comparison.label}: current FT Williams values now conflict. Resolve this field before sending it.")
            if comparison.validation_blocking or not comparison.update_included:
                reason = comparison.validation_message or comparison.update_exclusion_reason or "no valid update value is available"
                raise ValueError(f"{comparison.label}: {reason}. Correct this selected field or deselect it.")
            selected_field = field.model_copy(update={"proposed_value": comparison.proposed_value})
            self._validated_field_value(selected_field)
            chosen.append(selected_field)
        for comparison in review.fields:
            comparison.update_included = bool(comparison.update_included and comparison.field_id in selected)
        form_fields = [field for field in chosen if field.form_type == FormType.FORM_5500]
        schedule_fields = [field for field in chosen if field.form_type == FormType.SCHEDULE_A]
        identity = self._identity_from_review(review)
        identity["ftw_seq_no"] = review.ftw_seq_no or (review.schedule_a_match or {}).get("ftw_seq_no")
        review.update_xml_5500 = build_single_document_update_xml("DOL5500Data", form_fields, FormType.FORM_5500,
            transaction_type="1", current_values=review.form_5500_current_values, **identity) if form_fields else ""
        resolved_brokers = None
        if include_broker_updates:
            if not review.schedule_a_broker_rows and not self._can_replace_broker_roster(
                    [], review.schedule_a_records, identity.get("ftw_seq_no"), review.schedule_a_broker_roster):
                raise ValueError("No broker changes are available to send.")
            broker_error = self._review_validation_blocking_error(review, selected_field_ids=[], include_brokers=True,
                action="sending the selected broker rows")
            if broker_error:
                raise ValueError(broker_error)
            matches, resolved_brokers = self._resolve_schedule_a_brokers(review.schedule_a_broker_rows,
                review.schedule_a_records, identity.get("ftw_seq_no"), review.schedule_a_broker_matches,
                create_new=bool((review.schedule_a_match or {}).get("create_new")), broker_roster=review.schedule_a_broker_roster)
            if not all(match.resolved for match in matches):
                raise ValueError("The complete source broker list needs verification. Resolve its source/payment issues or deselect broker updates.")
        review.update_xml_schedule_a = ""
        if schedule_fields or include_broker_updates:
            if not review.schedule_a_match:
                raise ValueError("Select the correct FT Williams Schedule A before sending its selected fields.")
            review.update_xml_schedule_a = self._build_schedule_a_update_xml(schedule_fields,
                review.schedule_a_records, identity.get("ftw_seq_no"), identity,
                add_new_schedule_a=bool(review.schedule_a_match.get("create_new")),
                new_schedule_desc=review.schedule_a_match.get("schedule_desc"),
                schedule_a_broker_rows=resolved_brokers,
                form_5500_current_values=review.form_5500_current_values,
                merge_broker_roster=bool(include_broker_updates and review.schedule_a_broker_roster and review.schedule_a_broker_roster.write_strategy == 'MERGE'),
                replace_broker_roster=include_broker_updates and self._can_replace_broker_roster(
                    review.schedule_a_broker_rows, review.schedule_a_records, identity.get("ftw_seq_no"), review.schedule_a_broker_roster))
            if not review.update_xml_schedule_a:
                raise ValueError("Current FT Williams Schedule A data is incomplete. Refresh it before sending the selected fields.")

    def _prune_noop_update_payloads(self, review: FTWilliamsReview) -> None:
        if not self._comparison_has_updates(review.fields, FormType.FORM_5500):
            review.update_xml_5500 = ""
        if not (
            self._comparison_has_updates(review.fields, FormType.SCHEDULE_A)
            or self._review_has_broker_updates(review)
        ):
            review.update_xml_schedule_a = ""

    def _review_has_broker_updates(self, review: FTWilliamsReview) -> bool:
        extracted_rows = [
            row if isinstance(row, ScheduleABrokerRow) else ScheduleABrokerRow.model_validate(row)
            for row in review.schedule_a_broker_rows or []
        ]
        if review.schedule_a_broker_roster and review.schedule_a_broker_roster.write_strategy == 'MERGE':
            _, merged = self._resolve_schedule_a_brokers(extracted_rows, review.schedule_a_records,
                review.ftw_seq_no, review.schedule_a_broker_matches,
                create_new=bool((review.schedule_a_match or {}).get('create_new')),
                broker_roster=review.schedule_a_broker_roster)
            if not any(row is not None for row in merged):
                return False
            selected = next((r for r in review.schedule_a_records if str(r.get('ftw_seq_no')) == str(review.ftw_seq_no)), None)
            if not selected:
                return True
            try:
                xml = self._build_schedule_a_update_xml([], review.schedule_a_records, review.ftw_seq_no,
                    self._identity_from_review(review), schedule_a_broker_rows=merged, merge_broker_roster=True)
                expected = next(d for d in self._update_documents(xml, 'DOLScheduleAData')
                    if d.get('ScheduleDesc') == selected.get('query_results', {}).get('ScheduleDesc'))
                return bool(self._compare_readback_document(FormType.SCHEDULE_A, expected,
                    selected.get('query_results', {}), actual_subparts=selected.get('query_subparts', {})))
            except (FTWPayloadValidationError, StopIteration, ValueError):
                return True
        if self._can_replace_broker_roster(extracted_rows, review.schedule_a_records, review.ftw_seq_no, review.schedule_a_broker_roster):
            selected = next((record for record in review.schedule_a_records
                if str(record.get("ftw_seq_no")) == str(review.ftw_seq_no)), None)
            paid_rows = [row for row in extracted_rows if broker_row_has_payment(row)]
            if selected:
                # Compare the serialized whole roster, including purpose, with
                # fresh vendor data. Row order and obsolete match indexes do
                # not authorize an extra write or a duplicate recipient.
                try:
                    xml = self._build_schedule_a_update_xml([], review.schedule_a_records, review.ftw_seq_no,
                        self._identity_from_review(review), schedule_a_broker_rows=paid_rows, replace_broker_roster=True)
                    expected = next(d for d in self._update_documents(xml, "DOLScheduleAData")
                        if d.get("ScheduleDesc") == selected.get("query_results", {}).get("ScheduleDesc"))
                    return bool(self._compare_readback_document(FormType.SCHEDULE_A, expected,
                        selected.get("query_results", {}), actual_subparts=selected.get("query_subparts", {})))
                except (FTWPayloadValidationError, StopIteration, ValueError):
                    return True
        for match in review.schedule_a_broker_matches or []:
            if not match.resolved:
                continue
            if match.status == "AUTO_DEDUPLICATE":
                return True
            # AUTO_NEW is the deterministic outcome when no FT Williams row
            # matches the extracted broker. It is already resolved and must be
            # treated exactly like a reviewer-confirmed new row when deciding
            # whether a Schedule A update payload is needed.
            if match.status in {"CONFIRMED_NEW", "AUTO_NEW"}:
                return True
            if match.extracted_index < 0 or match.extracted_index >= len(extracted_rows):
                continue
            if not match.current_row:
                return True
            extracted = extracted_rows[match.extracted_index]
            if broker_identity_is_confirmed(extracted) and any(
                getattr(extracted, attr) != getattr(match.current_row, attr) for attr in BROKER_IDENTITY_ATTRIBUTES
            ):
                return True
            for attribute, tag in (
                ("commission_total", "CommPdAmtXX"),
                ("fee_total", "FeesPdAmtXX"),
                ("organization_code", "CodeXX"),
                ("purpose", "FeesPdTextXX"),
            ):
                proposed = getattr(extracted, attribute)
                current = getattr(match.current_row, attribute)
                if str(proposed or "").strip() and values_meaningfully_different(current, proposed, tag=tag):
                    return True
        return False

    def _trusted_schedule_a_preserved_values(
        self, review: FTWilliamsReview
    ) -> set[tuple[str, str]]:
        """Return exact FT-originated values that a replace payload may echo.

        These pairs are preservation evidence, not writable mappings. A changed
        value remains subject to the static FT contract, while repeatable broker
        rows are converted to the documented ``*XX`` multipart field names used
        in outgoing Schedule A XML.
        """
        trusted: set[tuple[str, str]] = set()
        for record in review.schedule_a_records or []:
            current_values = record.get("query_results") or record.get("values") or {}
            for tag, value in current_values.items():
                text = str(value or "").strip()
                if text:
                    trusted.add((str(tag), text))
            for broker in schedule_a_broker_multipart_rows(
                current_values,
                query_subparts=record.get("query_subparts") or {},
            ):
                for tag, value in broker.items():
                    text = str(value or "").strip()
                    if text:
                        trusted.add((str(tag), text))
        return trusted

    def _ftw_editability_status(self, current_values: dict[str, str]) -> dict[str, object]:
        values_by_key = {
            str(key or "").strip().casefold(): str(value or "").strip()
            for key, value in (current_values or {}).items()
        }
        locked_status = values_by_key.get("lockedstatus") or None
        signed_status = values_by_key.get("signedstatus") or None
        filing_status = values_by_key.get("filingstatus") or None
        normalized_lock = str(locked_status or "").strip().casefold()
        editable: bool | None = None
        if normalized_lock in {"locked", "1", "yes", "y", "true"}:
            editable = False
        elif normalized_lock in {"unlocked", "0", "no", "n", "false"}:
            editable = True
        return {
            "editable": editable,
            "locked_status": locked_status,
            "signed_status": signed_status,
            "filing_status": filing_status,
        }

    def _match_schedule_a_status(
        self,
        fields: list[ExtractedField],
        statuses: list[FTWilliamsStatusItem],
    ) -> FTWilliamsStatusItem | None:
        winners = self._top_schedule_a_matches(fields, statuses)
        return winners[0] if len(winners) == 1 else None

    def _top_schedule_a_matches(
        self,
        fields: list[ExtractedField],
        statuses: list[FTWilliamsStatusItem],
    ) -> list[FTWilliamsStatusItem]:
        eligible: list[tuple[int, FTWilliamsStatusItem]] = []
        for status in statuses:
            if not status.query_results or self._schedule_identity_conflicts(fields, status):
                continue
            details = self._schedule_match_details(fields, status)
            has_identity_evidence = details["strong_matches"] > 0 or (
                "Carrier name" in details["reasons"]
                and details["reasons"].count("Policy date") >= 2
            )
            if has_identity_evidence:
                eligible.append((details["score"], status))

        if not eligible:
            return []
        top_score = max(score for score, _ in eligible)
        return [status for score, status in eligible if score == top_score]

    @staticmethod
    def _declared_policy_alias_match(fields, current_values):
        from app.services.schedule_a_policy_aliases import declared_alias_target_match
        return declared_alias_target_match(fields,current_values)

    def _schedule_identity_conflicts(
        self,
        fields: list[ExtractedField],
        status: FTWilliamsStatusItem,
    ) -> bool:
        extracted_by_tag = {
            resolve_ftw_tag(field): field.proposed_value or field.value
            for field in fields
            if field.form_type == FormType.SCHEDULE_A
        }
        query_results = status.query_results or {}
        identity_pairs = [
            (
                self._normalize_contract(extracted_by_tag.get("InsContractNum")),
                self._normalize_contract(query_results.get("InsContractNum") or query_results.get("INS_CONTRACT_NUM")),
            ),
            (
                self._normalize_ein_digits(extracted_by_tag.get("InsCarrierEIN")),
                self._normalize_ein_digits(query_results.get("InsCarrierEIN") or query_results.get("INS_CARRIER_EIN")),
            ),
            (
                self._normalize_naic_identity(extracted_by_tag.get("InsCarrierNAICCode")),
                self._normalize_naic_identity(
                    query_results.get("InsCarrierNAICCode")
                    or query_results.get("INS_CARRIER_NAIC_CODE")
                    or query_results.get("NAICCode")
                    or query_results.get("NAIC_CODE")
                ),
            ),
        ]
        extracted_contract_value = extracted_by_tag.get("InsContractNum")
        current_contract_value = query_results.get("InsContractNum") or query_results.get("INS_CONTRACT_NUM")
        contract_matches = bool(
            identity_pairs[0][0]
            and identity_pairs[0][1]
            and (
                identity_pairs[0][0] == identity_pairs[0][1]
                or self._grouped_contract_matches_various(
                    extracted_contract_value,
                    current_contract_value,
                )
                or self._lincoln_reporting_unit_match(fields, query_results)
                or self._declared_policy_alias_match(fields, query_results)
            )
        )
        contract_conflict = bool(identity_pairs[0][0] and identity_pairs[0][1] and not contract_matches)
        ein_conflict = bool(
            identity_pairs[1][0]
            and identity_pairs[1][1]
            and identity_pairs[1][0] != identity_pairs[1][1]
            and not contract_matches
        )
        naic_conflict = bool(
            identity_pairs[2][0]
            and identity_pairs[2][1]
            and identity_pairs[2][0] != identity_pairs[2][1]
        )
        benefit_tags={'HealthInd','DentalInd','VisionInd','LifeInsurInd','LongTermDisabInd','TempDisabInd'}
        source_benefits={tag for tag in benefit_tags if self._indicator_is_true(extracted_by_tag.get(tag))}
        current_benefits={tag for tag in benefit_tags if self._indicator_is_true(query_results.get(tag))}
        benefit_conflict=bool(source_benefits and current_benefits and source_benefits.isdisjoint(current_benefits))
        return contract_conflict or ein_conflict or naic_conflict or benefit_conflict

    def _merge_schedule_statuses(
        self,
        primary: list[FTWilliamsStatusItem],
        fallback: list[FTWilliamsStatusItem],
    ) -> list[FTWilliamsStatusItem]:
        merged: dict[str, FTWilliamsStatusItem] = {}
        anonymous: list[FTWilliamsStatusItem] = []
        safe_fallback = [
            status
            for status in fallback
            if status.query_result_record_count == 1
        ]
        for status in [*primary, *safe_fallback]:
            seq = str(status.ftw_seq_no or "").strip()
            if not seq:
                anonymous.append(status)
                continue
            existing = merged.get(seq)
            if not existing or (
                not self._schedule_status_identity_conflicts(existing, status)
                and self._schedule_status_richness(status) >= self._schedule_status_richness(existing)
            ):
                merged[seq] = status
        return [
            *sorted(merged.values(), key=lambda item: self._sequence_sort_key(item.ftw_seq_no)),
            *anonymous,
        ]

    def _schedule_status_identity_conflicts(
        self,
        existing: FTWilliamsStatusItem,
        incoming: FTWilliamsStatusItem,
    ) -> bool:
        existing_values = existing.query_results or {}
        incoming_values = incoming.query_results or {}
        pairs = [
            (
                self._normalize_contract(existing_values.get("InsContractNum") or existing_values.get("INS_CONTRACT_NUM")),
                self._normalize_contract(incoming_values.get("InsContractNum") or incoming_values.get("INS_CONTRACT_NUM")),
            ),
            (
                self._normalize_ein_digits(existing_values.get("InsCarrierEIN") or existing_values.get("INS_CARRIER_EIN")),
                self._normalize_ein_digits(incoming_values.get("InsCarrierEIN") or incoming_values.get("INS_CARRIER_EIN")),
            ),
            (
                self._normalize_naic_identity(
                    existing_values.get("InsCarrierNAICCode") or existing_values.get("INS_CARRIER_NAIC_CODE")
                ),
                self._normalize_naic_identity(
                    incoming_values.get("InsCarrierNAICCode") or incoming_values.get("INS_CARRIER_NAIC_CODE")
                ),
            ),
        ]
        if any(left and right and left != right for left, right in pairs):
            return True

        existing_description = normalize_compare_value(
            existing_values.get("ScheduleDesc") or existing_values.get("SCHEDULE_DESC")
        )
        incoming_description = normalize_compare_value(
            incoming_values.get("ScheduleDesc") or incoming_values.get("SCHEDULE_DESC")
        )
        return bool(existing_description and incoming_description and existing_description != incoming_description)

    def _schedule_status_richness(self, status: FTWilliamsStatusItem) -> int:
        values = status.query_results or {}
        important = [
            "InsCarrierName",
            "INS_CARRIER_NAME",
            "InsCarrierEIN",
            "INS_CARRIER_EIN",
            "InsCarrierNAICCode",
            "INS_CARRIER_NAIC_CODE",
            "InsContractNum",
            "INS_CONTRACT_NUM",
            "ScheduleDesc",
            "PlanYearBeginDate",
            "PlanYearEndDate",
            "InsPolicyFromDate",
            "InsPolicyToDate",
        ]
        important_count = len([key for key in important if str(values.get(key) or "").strip()])
        filled_count = len([value for value in values.values() if str(value or "").strip()])
        return important_count * 10 + filled_count

    def _schedule_match_score(self, fields: list[ExtractedField], status: FTWilliamsStatusItem) -> tuple[int, int]:
        details = self._schedule_match_details(fields, status)
        return int(details["score"]), int(details["filled"])

    def _schedule_match_details(self, fields: list[ExtractedField], status: FTWilliamsStatusItem) -> dict:
        extracted_by_tag = {resolve_ftw_tag(field): field.proposed_value or field.value for field in fields if field.form_type == FormType.SCHEDULE_A}
        score = 0
        strong_matches = 0
        reasons: list[str] = []
        query_results = status.query_results or {}
        extracted_contract_value = extracted_by_tag.get("InsContractNum")
        current_contract_value = query_results.get("InsContractNum") or query_results.get("INS_CONTRACT_NUM")
        extracted_contract_exact = self._contract_text(extracted_contract_value)
        current_contract_exact = self._contract_text(current_contract_value)
        extracted_contract = self._normalize_contract(extracted_contract_value)
        current_contract = self._normalize_contract(current_contract_value)
        if self._grouped_contract_matches_various(
            extracted_contract_value,
            current_contract_value,
        ):
            score += 8
            strong_matches += 1
            reasons.append("Contract group")
        elif (
            extracted_contract_exact
            and current_contract_exact
            and extracted_contract_exact == current_contract_exact
        ):
            score += 12
            strong_matches += 1
            reasons.append("Exact contract")
        elif (
            extracted_contract and current_contract and extracted_contract == current_contract
        ) or self._lincoln_reporting_unit_match(fields, query_results) or self._declared_policy_alias_match(fields, query_results):
            score += 8
            strong_matches += 1
            reasons.append("Contract")

        extracted_carrier_ein = self._normalize_ein_digits(extracted_by_tag.get("InsCarrierEIN"))
        current_carrier_ein = self._normalize_ein_digits(query_results.get("InsCarrierEIN") or query_results.get("INS_CARRIER_EIN"))
        if extracted_carrier_ein and current_carrier_ein and extracted_carrier_ein == current_carrier_ein:
            score += 7
            strong_matches += 1
            reasons.append("Carrier EIN")

        extracted_naic = self._normalize_naic_identity(extracted_by_tag.get("InsCarrierNAICCode"))
        current_naic = self._normalize_naic_identity(
            query_results.get("InsCarrierNAICCode")
            or query_results.get("INS_CARRIER_NAIC_CODE")
            or query_results.get("InsCarrierNAIC")
            or query_results.get("INS_CARRIER_NAIC")
            or query_results.get("NAICCode")
            or query_results.get("NAIC_CODE")
        )
        if extracted_naic and current_naic and extracted_naic == current_naic:
            score += 6
            strong_matches += 1
            reasons.append("NAIC")

        extracted_carrier = normalize_compare_value(extracted_by_tag.get("InsCarrierName"))
        current_carrier = normalize_compare_value(query_results.get("InsCarrierName") or query_results.get("INS_CARRIER_NAME"))
        if extracted_carrier and current_carrier:
            if extracted_carrier == current_carrier:
                score += 4
                reasons.append("Carrier name")
            elif extracted_carrier in current_carrier or current_carrier in extracted_carrier:
                score += 2
                reasons.append("Carrier name partial")

        benefit_tags = (
            "HealthInd",
            "DentalInd",
            "VisionInd",
            "LifeInsurInd",
            "LongTermDisabInd",
            "TempDisabInd",
            "PpoInd",
            "PrescriptDrugInd",
            "IndemnityInd",
        )
        matched_benefit = False
        for tag in benefit_tags:
            if self._indicator_is_true(extracted_by_tag.get(tag)) and self._indicator_is_true(query_results.get(tag)):
                matched_benefit = True
                break
        contract_hint = self._contract_benefit_hint(extracted_contract_value)
        if contract_hint and self._indicator_is_true(query_results.get(contract_hint)):
            matched_benefit = True
        if matched_benefit:
            score += 5
            reasons.append("Benefit type")

        date_pairs = [
            ("InsPolicyFromDate", query_results.get("InsPolicyFromDate") or query_results.get("INS_POLICY_FROM_DATE")),
            ("InsPolicyToDate", query_results.get("InsPolicyToDate") or query_results.get("INS_POLICY_TO_DATE")),
            ("PlanYearBeginDate", query_results.get("PlanYearBeginDate")),
            ("PlanYearEndDate", query_results.get("PlanYearEndDate")),
        ]
        for extracted_tag, current_value in date_pairs:
            extracted_value = extracted_by_tag.get(extracted_tag)
            if extracted_value and current_value and self._same_date(str(extracted_value), str(current_value)):
                score += 1
                reasons.append("Policy date")
        filled = len([value for value in status.query_results.values() if str(value or "").strip()])
        return {
            "score": score,
            "strong_matches": strong_matches,
            "filled": filled,
            "reasons": reasons,
        }

    def _lincoln_reporting_unit_match(
        self, fields: list[ExtractedField], current: dict[str, str]
    ) -> ExtractedField | None:
        """Use a separately printed zero reporting unit as match evidence without shortening ambiguous IDs."""
        policy = current.get("InsContractNum") or current.get("INS_CONTRACT_NUM")
        current_ein = self._normalize_ein_digits(current.get("InsCarrierEIN") or current.get("INS_CARRIER_EIN"))
        if not policy or not current_ein:
            return None
        source_ein = self._field_value_by_rule(fields, "schedule_a_part_i_1b_insurance_carrier_ein")
        carrier = self._field_value_by_rule(fields, "schedule_a_part_i_1a_name_of_insurance_company")
        if current_ein != self._normalize_ein_digits(source_ein) or self._carrier_identity_key(carrier) not in {
            "LINCOLNNATIONALLIFEINSURANCECOMPANY",
            "THELINCOLNNATIONALLIFEINSURANCECOMPANY",
        }:
            return None
        field = next((field for field in fields
                      if field.mapped_rule_key == "schedule_a_part_i_1d_contract_policy_number"), None)
        if (
            field is None or field.source_document_type != DocumentType.SCHEDULE_A
            or field.status != ExtractedFieldStatus.MATCHED or not field.page
        ):
            return None
        policy_lines = re.findall(
            r"^[ \t]*\([ \t]*d[ \t]*\)[ \t]*Contract[ \t]+or[ \t]+identification"
            r"[ \t]+number[ \t]*:[ \t]*([^\r\n]*)",
            field.source_text or "",
            re.IGNORECASE | re.MULTILINE,
        )
        if len(policy_lines) != 1:
            return None
        match = re.fullmatch(r"([A-Za-z0-9]+)[ \t]+00000[ \t]*", policy_lines[0])
        if match and (
            self._identity_key(field.value) == match[1].upper() + "00000"
            and self._normalize_contract(match[1]) == self._normalize_contract(policy)
            and (
                self._identity_key(field.proposed_value or field.value) == self._identity_key(field.value)
                or self._normalize_contract(field.proposed_value) == self._normalize_contract(policy)
            )
        ):
            return field
        return None

    def _normalize_contract(self, value: object) -> str:
        text = self._contract_text(value)
        if not text:
            return ""
        # Aetna appends the benefit name to a shared group contract while FTW
        # stores the base contract and distinguishes the rows with benefit
        # indicators. Keep the suffix as a matching hint, not identifier data.
        text = re.sub(r"(?:MEDICAL|DENTAL)$", "", text)
        # FT Williams normalizes policy identifiers by dropping leading zeroes
        # from numeric runs even when they follow an alphabetic prefix (for
        # example, ``LK 0751856`` is returned as ``LK 751856``). Treat those
        # representations as the same contract while preserving all letters.
        return re.sub(r"\d+", lambda match: match.group(0).lstrip("0") or "0", text)

    @staticmethod
    def _indicator_is_true(value: object) -> bool:
        return str(value or "").strip().casefold() in {"1", "y", "yes", "true", "x", "checked"}

    @staticmethod
    def _contract_benefit_hint(value: object) -> str | None:
        text = str(value or "").strip().casefold()
        if re.search(r"(?:^|[-_/\s])dental$", text):
            return "DentalInd"
        if re.search(r"(?:^|[-_/\s])medical$", text):
            return "HealthInd"
        return None

    @classmethod
    def _grouped_contract_matches_various(
        cls,
        extracted_value: object,
        current_value: object,
    ) -> bool:
        """Treat an explicit multi-contract source bundle as FTW ``VARIOUS``.

        EyeMed prints multiple policy rows while the Plan Worksheet and FTW
        intentionally store the combined record as VARIOUS. A separator is
        required so an ordinary single contract can never take this path.
        """
        extracted_text = str(extracted_value or "").strip()
        current_text = cls._contract_text(current_value)
        has_separator = bool(re.search(r"[/,;]", extracted_text))
        if not has_separator or len(re.sub(r"\D", "", extracted_text)) < 8:
            return False
        if current_text == "VARIOUS":
            return True
        extracted_contracts = {
            cls._contract_text(value)
            for value in re.split(r"[/,;]", extracted_text)
            if cls._contract_text(value)
        }
        return bool(current_text and current_text in extracted_contracts)

    @staticmethod
    def _contract_text(value: object) -> str:
        text = str(value or "").strip().upper()
        # Lincoln prints an all-zero reporting-unit suffix after the policy
        # number, while FT Williams stores only the policy number. Preserve a
        # real nonzero suffix (for example 23109) and remove only five zeros.
        text = re.sub(r"(?<=\d)\s+0{5}$", "", text)
        return re.sub(r"[^A-Za-z0-9]", "", text)

    @staticmethod
    def _normalize_naic_identity(value: object) -> str:
        # Only complete five-digit codes (including the printed zero-padded
        # format) can confirm or contradict a candidate's identity.
        from app.services.source_value_formats import printed_naic_company_code
        code=printed_naic_company_code(value)
        return code if code and code!='00000' else ''

    def _schedule_match_payload(self, status: FTWilliamsStatusItem, fields: list[ExtractedField]) -> dict:
        match_details = self._schedule_match_details(fields, status)
        return {
            "ftw_seq_no": status.ftw_seq_no,
            "score": match_details["score"],
            "strong_matches": match_details["strong_matches"],
            "match_reasons": match_details["reasons"],
            "carrier": status.query_results.get("InsCarrierName") or status.query_results.get("INS_CARRIER_NAME"),
            "carrier_ein": status.query_results.get("InsCarrierEIN") or status.query_results.get("INS_CARRIER_EIN"),
            "naic": status.query_results.get("InsCarrierNAICCode") or status.query_results.get("INS_CARRIER_NAIC_CODE"),
            "contract": status.query_results.get("InsContractNum") or status.query_results.get("INS_CONTRACT_NUM"),
            "description": status.query_results.get("ScheduleDesc") or status.query_results.get("SCHEDULE_DESC"),
            "has_current_data": bool(status.query_results),
        }

    def _schedule_match_payload_preserving_decision(
        self,
        status: FTWilliamsStatusItem,
        fields: list[ExtractedField],
        existing_review: FTWilliamsReview | None,
    ) -> dict:
        payload = self._schedule_match_payload(status, fields)
        existing_match = existing_review.schedule_a_match if existing_review else None
        if (
            existing_match
            and str(existing_match.get("source") or "").upper() == "MANUAL"
            and str(existing_match.get("ftw_seq_no") or "").strip() == str(status.ftw_seq_no or "").strip()
        ):
            payload["source"] = "MANUAL"
        return payload

    def _schedule_candidate_payloads(self, statuses: list[FTWilliamsStatusItem], fields: list[ExtractedField]) -> list[dict]:
        candidates: list[dict] = []
        seen: set[str] = set()
        for status in statuses:
            seq = str(status.ftw_seq_no or "").strip()
            if not seq or seq in seen:
                continue
            seen.add(seq)
            match_details = self._schedule_match_details(fields, status)
            candidates.append(
                {
                    "ftw_seq_no": seq,
                    "score": match_details["score"],
                    "strong_matches": match_details["strong_matches"],
                    "match_reasons": match_details["reasons"],
                    "carrier": status.query_results.get("InsCarrierName") or status.query_results.get("INS_CARRIER_NAME"),
                    "carrier_ein": status.query_results.get("InsCarrierEIN") or status.query_results.get("INS_CARRIER_EIN"),
                    "naic": status.query_results.get("InsCarrierNAICCode") or status.query_results.get("INS_CARRIER_NAIC_CODE"),
                    "contract": status.query_results.get("InsContractNum") or status.query_results.get("INS_CONTRACT_NUM"),
                    "description": status.query_results.get("ScheduleDesc") or status.query_results.get("SCHEDULE_DESC"),
                    "plan_year_begin": status.query_results.get("PlanYearBeginDate"),
                    "plan_year_end": status.query_results.get("PlanYearEndDate"),
                    "has_current_data": bool(status.query_results),
                    "status": "Current data loaded" if status.query_results else "Sequence found, details unavailable",
                }
            )
        return sorted(candidates, key=lambda item: (-int(item.get("score") or 0), self._sequence_sort_key(item.get("ftw_seq_no"))))

    def _schedule_record_payloads(self, statuses: list[FTWilliamsStatusItem]) -> list[dict]:
        records: list[dict] = []
        seen: set[str] = set()
        for status in statuses:
            seq = str(status.ftw_seq_no or "").strip()
            if not seq or seq in seen or not status.query_results:
                continue
            seen.add(seq)
            records.append(
                {
                    "ftw_seq_no": seq,
                    "carrier": status.query_results.get("InsCarrierName") or status.query_results.get("INS_CARRIER_NAME"),
                    "carrier_ein": status.query_results.get("InsCarrierEIN") or status.query_results.get("INS_CARRIER_EIN"),
                    "contract": status.query_results.get("InsContractNum") or status.query_results.get("INS_CONTRACT_NUM"),
                    "query_results": dict(status.query_results),
                    "query_subparts": {
                        name: [dict(row) for row in rows]
                        for name, rows in (status.query_subparts or {}).items()
                    },
                }
            )
        return sorted(records, key=lambda item: self._sequence_sort_key(item.get("ftw_seq_no")))

    def _merge_schedule_candidate_payloads(
        self,
        candidates: list[dict],
        selected_status: FTWilliamsStatusItem,
        fields: list[ExtractedField],
    ) -> list[dict]:
        selected_candidate = self._schedule_match_payload(selected_status, fields)
        selected_seq = str(selected_candidate.get("ftw_seq_no") or "").strip()
        if not candidates:
            return [selected_candidate] if selected_seq else []

        merged: list[dict] = []
        seen_selected = False
        for candidate in candidates:
            seq = str(candidate.get("ftw_seq_no") or "").strip()
            if selected_seq and seq == selected_seq:
                merged.append({**candidate, **selected_candidate})
                seen_selected = True
            else:
                merged.append(candidate)
        if selected_seq and not seen_selected:
            merged.append(selected_candidate)
        return sorted(merged, key=lambda item: (-int(item.get("score") or 0), self._sequence_sort_key(item.get("ftw_seq_no"))))

    def _merge_schedule_record_payloads(self, records: list[dict], selected_status: FTWilliamsStatusItem) -> list[dict]:
        selected_records = self._schedule_record_payloads([selected_status])
        if not selected_records:
            return records
        selected_record = selected_records[0]
        selected_seq = str(selected_record.get("ftw_seq_no") or "").strip()
        merged: list[dict] = []
        replaced = False
        for record in records:
            if selected_seq and str(record.get("ftw_seq_no") or "").strip() == selected_seq:
                merged.append(selected_record)
                replaced = True
            else:
                merged.append(record)
        if not replaced:
            merged.append(selected_record)
        return sorted(merged, key=lambda item: self._sequence_sort_key(item.get("ftw_seq_no")))

    def _build_schedule_a_update_xml(
        self,
        safe_schedule_a_fields: list[ExtractedField],
        schedule_a_records: list[dict],
        matched_ftw_seq_no: str | None,
        identity: dict,
        *,
        all_record_fields: list[ExtractedField] | None = None,
        schedule_update_blocked: bool = False,
        add_new_schedule_a: bool = False,
        new_schedule_desc: str | None = None,
        schedule_a_broker_rows: list | None = None,
        form_5500_current_values: dict[str, str] | None = None,
        replace_broker_roster: bool = False,
        merge_broker_roster: bool = False,
    ) -> str:
        if schedule_update_blocked:
            return ""
        if add_new_schedule_a:
            return build_schedule_a_records_update_xml(
                schedule_a_records,
                None,
                [],
                all_record_fields=all_record_fields,
                add_new_fields=safe_schedule_a_fields,
                new_schedule_desc=new_schedule_desc,
                transaction_type="2",
                schedule_a_broker_rows=schedule_a_broker_rows,
                replace_broker_roster=replace_broker_roster,
                merge_broker_roster=merge_broker_roster,
                form_5500_current_values=form_5500_current_values,
                **{key: value for key, value in identity.items() if key != "ftw_seq_no"},
            )
        matched_seq = str(matched_ftw_seq_no or "").strip()
        matched_record = next(
            (record for record in schedule_a_records if matched_seq and str(record.get("ftw_seq_no") or "").strip() == matched_seq),
            None,
        )
        matched_current = (matched_record or {}).get("query_results") or {}
        if not schedule_a_records or not matched_current:
            return ""
        return build_schedule_a_records_update_xml(
            schedule_a_records,
            matched_ftw_seq_no,
            safe_schedule_a_fields,
            all_record_fields=all_record_fields,
            transaction_type="2",
            schedule_a_broker_rows=schedule_a_broker_rows,
            replace_broker_roster=replace_broker_roster,
            merge_broker_roster=merge_broker_roster,
            **{key: value for key, value in identity.items() if key != "ftw_seq_no"},
        )

    def _missing_schedule_a_records_for_safe_send(self, review: FTWilliamsReview, *, check_brokers: bool = True) -> str | None:
        if check_brokers and review.schedule_a_broker_rows and not review.schedule_a_broker_match_complete:
            return "The complete source broker roster must be verified before replacing FTWilliam brokers."
        has_schedule_xml = bool(review.update_xml_schedule_a and "DOLScheduleAData" in review.update_xml_schedule_a)
        has_schedule_updates = any(
            field.form_type == FormType.SCHEDULE_A
            and field.changed
            and field.update_included
            and field.decision == FTWFieldDecision.WILL_UPDATE
            for field in review.fields or []
        )
        if not has_schedule_xml:
            if has_schedule_updates:
                return "Cannot safely send Schedule A because the replace-style Schedule A XML was not built. Query current FT Williams Schedule A records first."
            return None
        if not review.schedule_a_match:
            return "A current FT Williams Schedule A must be matched before sending a replace-style Schedule A update."
        is_new_schedule = bool(review.schedule_a_match.get("create_new"))
        if is_new_schedule:
            possible_error = self._padded_contract_review_error(review.schedule_a_match, review.schedule_a_records)
            if possible_error:
                return possible_error
        if not is_new_schedule and not str(review.schedule_a_match.get("ftw_seq_no") or "").strip():
            return "A current FT Williams Schedule A sequence must be selected before sending a Schedule A update."
        candidate_seqs = {
            str(candidate.get("ftw_seq_no") or "").strip()
            for candidate in review.schedule_a_candidates or []
            if str(candidate.get("ftw_seq_no") or "").strip()
        }
        record_seqs = {
            str(record.get("ftw_seq_no") or "").strip()
            for record in review.schedule_a_records or []
            if str(record.get("ftw_seq_no") or "").strip() and record.get("query_results")
        }
        missing = sorted(candidate_seqs - record_seqs, key=self._sequence_sort_key)
        if missing:
            action = "add" if is_new_schedule else "send"
            return f"Cannot safely {action} Schedule A because existing FT Williams Schedule A records were not fully fetched: {', '.join(missing)}."
        single_record_only = bool(
            getattr(get_settings(), "ftwlink_schedule_a_single_record_only", False)
        )
        if single_record_only:
            if is_new_schedule and record_seqs:
                return (
                    "Cannot safely add a new Schedule A in single-record mode because the plan must have "
                    "no current Schedule A records."
                )
            if not is_new_schedule and len(record_seqs) != 1:
                return (
                    "Cannot safely update Schedule A in single-record mode because exactly one current "
                    f"Schedule A is required; FT Williams returned {len(record_seqs)}."
                )
        xml_schedule_count = str(review.update_xml_schedule_a or "").count("<DOLScheduleAData>")
        expected_schedule_count = len(record_seqs) + (1 if is_new_schedule else 0)
        if xml_schedule_count != expected_schedule_count:
            return (
                f"Cannot safely send Schedule A because XML contains {xml_schedule_count} Schedule A record(s) "
                f"but exactly {expected_schedule_count} record(s) are expected from the fresh snapshot."
            )
        resolved_broker_rows = []
        if check_brokers:
            _, resolved_broker_rows = self._resolve_schedule_a_brokers(
                review.schedule_a_broker_rows,
                review.schedule_a_records,
                review.schedule_a_match.get("ftw_seq_no"),
                review.schedule_a_broker_matches,
                create_new=is_new_schedule,
                broker_roster=review.schedule_a_broker_roster,
            )
        replacement_gaps = schedule_a_replacement_data_gaps(
            list(review.schedule_a_records or []),
            review.update_xml_schedule_a,
            matched_ftw_seq_no=None if is_new_schedule else review.schedule_a_match.get("ftw_seq_no"),
            require_exact_payment_controls=True,
            schedule_a_broker_rows=resolved_broker_rows,
            replace_broker_roster=check_brokers and self._can_replace_broker_roster(
                review.schedule_a_broker_rows, review.schedule_a_records, review.schedule_a_match.get("ftw_seq_no"), review.schedule_a_broker_roster),
            merge_broker_roster=bool(check_brokers and review.schedule_a_broker_roster
                and review.schedule_a_broker_roster.write_strategy == 'MERGE'),
        )
        if replacement_gaps:
            details = "; ".join(replacement_gaps[:5])
            if len(replacement_gaps) > 5:
                details += f"; and {len(replacement_gaps) - 5} more"
            return f"Cannot safely send Schedule A because replacement data is incomplete: {details}."
        if is_new_schedule:
            return None
        selected_seq = str(review.schedule_a_match.get("ftw_seq_no") or "").strip()
        if selected_seq not in record_seqs:
            return f"Cannot safely send Schedule A because selected FT Williams Schedule A sequence {selected_seq} was not fetched."
        selected_record = next(
            (
                record
                for record in review.schedule_a_records or []
                if str(record.get("ftw_seq_no") or "").strip() == selected_seq
            ),
            None,
        )
        identity_error = self._schedule_a_match_identity_error(
            review.schedule_a_match,
            selected_record or {},
        )
        if identity_error:
            return identity_error
        return None

    def _schedule_a_match_identity_error(self, selected: dict, record: dict) -> str | None:
        current = record.get("query_results") or {}
        comparisons = [
            (
                "carrier name",
                normalize_compare_value(selected.get("carrier")),
                normalize_compare_value(record.get("carrier") or current.get("InsCarrierName") or current.get("INS_CARRIER_NAME")),
            ),
            (
                "carrier EIN",
                self._normalize_ein_digits(selected.get("carrier_ein")),
                self._normalize_ein_digits(record.get("carrier_ein") or current.get("InsCarrierEIN") or current.get("INS_CARRIER_EIN")),
            ),
            (
                "policy number",
                self._contract_text(selected.get("contract")),
                self._contract_text(record.get("contract") or current.get("InsContractNum") or current.get("INS_CONTRACT_NUM")),
            ),
        ]
        conflicts = [label for label, expected, actual in comparisons if expected and actual and expected != actual]
        if not conflicts:
            return None
        return (
            "Cannot safely send Schedule A because the selected record identity changed after refresh "
            f"({', '.join(conflicts)}). Re-select the Schedule A and review the latest FT Williams values."
        )

    def _matching_existing_schedule_a_for_create(
        self,
        fields: list[ExtractedField],
        records: list[dict],
        *,
        expected_schedule_desc: str | None = None,
    ) -> dict | None:
        """Reconcile a create-new decision to the exact row FT Williams assigned."""
        expected_desc_key = normalize_compare_value(expected_schedule_desc)
        expected_ein = self._normalize_ein_digits(next(
            (field.proposed_value or field.value for field in fields
             if field.form_type == FormType.SCHEDULE_A and resolve_ftw_tag(field) == "InsCarrierEIN"),
            None,
        ))
        identity_matches = []
        for record in records:
            current = record.get("query_results") or {}
            if not isinstance(current, dict) or not current:
                continue
            current_ein = self._normalize_ein_digits(current.get("InsCarrierEIN") or current.get("INS_CARRIER_EIN"))
            if expected_ein and current_ein and expected_ein != current_ein:
                continue
            status = FTWilliamsStatusItem(
                type="ScheduleA",
                error_code="0",
                ftw_seq_no=str(record.get("ftw_seq_no") or "").strip() or None,
                query_results=dict(current),
            )
            details = self._schedule_match_details(fields, status)
            reasons = set(details["reasons"])
            contract_matches = bool({"Exact contract", "Contract"} & reasons)
            carrier_matches = bool({"Carrier EIN", "NAIC", "Carrier name", "Carrier name partial"} & reasons)
            if contract_matches and carrier_matches and not self._schedule_identity_conflicts(fields, status):
                identity_matches.append(record)
        # Description is a disambiguating label, not policy identity. Parallel
        # filings from the same carrier can generate the same eight characters.
        description_matches = [
            record for record in identity_matches
            if expected_desc_key and normalize_compare_value(
                (record.get("query_results") or {}).get("ScheduleDesc")
            ) == expected_desc_key
        ]
        if len(description_matches) == 1:
            return description_matches[0]
        return identity_matches[0] if len(identity_matches) == 1 else None

    def _automatic_new_schedule_a_match(
        self,
        fields: list[ExtractedField],
        statuses: list[FTWilliamsStatusItem],
        records: list[dict],
    ) -> dict | None:
        """Create a new Schedule A only from a complete, trusted identity pair."""
        contract_field = next(
            (
                field for field in fields
                if field.mapped_rule_key == "schedule_a_part_i_1d_contract_policy_number"
            ),
            None,
        )
        ein_field = next(
            (
                field for field in fields
                if field.mapped_rule_key == "schedule_a_part_i_1b_insurance_carrier_ein"
            ),
            None,
        )
        if not contract_field or not ein_field:
            return None
        if any(field.status in {ExtractedFieldStatus.IGNORED,ExtractedFieldStatus.MISSING}
               or field.keep_current_context for field in (contract_field,ein_field)):
            return None
        contract = contract_field.proposed_value or contract_field.value
        carrier_ein = ein_field.proposed_value or ein_field.value
        normalized_contract = self._normalize_contract(contract)
        normalized_ein = self._normalize_ein_digits(carrier_ein)
        from app.services.source_value_formats import usable_policy_identifier
        if (not usable_policy_identifier(contract) or len(normalized_ein)!=9
                or re.search(r'[A-Za-z]',str(carrier_ein))
                or any(v.status=='ERROR' and v.validator in {'policy_group_isolation',
                    'multiple_schedule_a_records','multiple_schedule_a_policy_groups','eyemed_contract_grouping_required'}
                    for field in fields for v in field.validation_results)):
            return None
        if self._possible_padded_contract_matches({'contract': contract, 'carrier_ein': carrier_ein}, records):
            return None
        from app.services.schedule_a_policy_aliases import possible_alias_target
        for status in statuses:
            current = status.query_results or {}
            if possible_alias_target(fields,current):
                return None
            current_contract_value = current.get("InsContractNum") or current.get("INS_CONTRACT_NUM")
            contract_matches = (
                self._normalize_contract(current_contract_value) == normalized_contract
                or self._grouped_contract_matches_various(contract, current_contract_value)
                or self._declared_policy_alias_match(fields, current)
            )
            current_ein = self._normalize_ein_digits(
                current.get("InsCarrierEIN") or current.get("INS_CARRIER_EIN")
            )
            if contract_matches and current_ein == normalized_ein:
                return None
        payload = FTWilliamsScheduleAMatchRequest(create_new=True)
        schedule_desc = self._schedule_desc_from_payload_or_fields(payload, fields, records)
        return {
            "ftw_seq_no": None,
            "score": None,
            "carrier": self._field_value_by_rule(
                fields,
                "schedule_a_part_i_1a_name_of_insurance_company",
            ),
            "carrier_ein": carrier_ein,
            "contract": contract,
            "schedule_desc": schedule_desc,
            "create_new": True,
            "source": "AUTO_NEW_SCHEDULE_A",
        }

    def _sequence_sort_key(self, value: object) -> tuple[int, str]:
        text = str(value or "").strip()
        if text.isdigit():
            return int(text), text
        return 10_000, text

    def _schedule_desc_from_payload_or_fields(
        self,
        payload: FTWilliamsScheduleAMatchRequest,
        fields: list[ExtractedField],
        records: list[dict],
    ) -> str:
        existing = {
            str((record.get("query_results") or {}).get("ScheduleDesc") or "").strip().upper()
            for record in records
            if isinstance(record.get("query_results"), dict)
        }
        source = (
            payload.schedule_desc
            or payload.carrier
            or self._field_value_by_rule(fields, "schedule_a_part_i_1a_name_of_insurance_company")
            or "SCHEDULE"
        )
        base = re.sub(r"[^A-Z0-9]", "", str(source).upper())[:8] or "SCHEDULE"
        if base not in existing:
            return base
        digits = len(str(len(existing) + 1))
        if digits > 8:
            raise ValueError("No unique eight-character Schedule A description is available.")
        stem = base[:8 - digits]
        for index in range(1, len(existing) + 2):
            candidate = f"{stem}{index:0{digits}d}"
            if candidate not in existing:
                return candidate
        raise ValueError("No unique eight-character Schedule A description is available.")

    async def _plan_lookup_identifiers(self, fields: list[ExtractedField], filing=None) -> dict:
        identifiers = self._extract_plan_lookup_identifiers(fields, filing)
        if not filing or not filing.schedule_a_parent_filing_id:
            return identifiers
        if any(document.get("filing_year") for document in filing.package_documents):
            return identifiers
        # Legacy child views omitted filing-year metadata. Recover only the
        # still-bound original upload's year, not the policy's ending year or
        # a deployment default. No source records or manual choices are edited.
        from app.services.schedule_a_group_workflow import assert_group_current, _has_reviewer_choice
        repo = get_repository()
        await assert_group_current(filing, repo)
        parent = await repo.get_validation_filing(filing.schedule_a_parent_filing_id)
        parent_fields = await repo.list_fields(parent.id)
        year = self._filing_year_from_filing(parent, parent_fields)
        if not year:
            raise ValueError("Confirm the original upload's filing year before preparing its benefit views.")
        existing = await repo.get_ftwilliams_review(filing.id)
        if existing and existing.year and existing.year != year:
            manual_target = str((existing.schedule_a_match or {}).get("source") or "").upper() == "MANUAL"
            protected = (manual_target or existing.plan_year_resolution or existing.update_receipt
                         or existing.update_attempted_count or existing.active_failure
                         or any(_has_reviewer_choice(f) for f in fields))
            if protected:
                raise ValueError("The original filing year differs from the benefit view's reviewed target; preserve its choices and confirm the destination year.")
        identifiers["year"] = year
        return identifiers

    def _extract_plan_lookup_identifiers(self, fields: list[ExtractedField], filing=None) -> dict:
        sponsor_ein = self._normalize_ein(
            self._first_field_value(
                fields,
                rule_keys=[
                    "form_5500_part_i_1e_plan_sponsor_ein",
                    "schedule_a_part_iv_4c_sponsor_ein",
                ],
                ftw_tags=["SPONS_DFE_EIN", "SCH_A_EIN"],
                label_needles=["sponsor ein", "employer identification"],
            )
        )
        plan_number = self._normalize_plan_number(
            self._first_field_value(
                fields,
                rule_keys=[
                    "form_5500_part_i_1b_plan_number_pn",
                    "schedule_a_part_iv_4b_plan_number_pn",
                ],
                ftw_tags=["SPONS_DFE_PN", "SCH_A_PLAN_NUM"],
                label_needles=["plan number", "pn"],
            )
        )
        package_filing_year = self._filing_year_from_filing(filing, fields)
        year = package_filing_year or self._normalize_year(
            self._first_field_value(
                fields,
                rule_keys=[
                    "form_5500_part_i_7_plan_year_ending_date",
                    "schedule_a_part_iv_4e_plan_year_ending_date",
                ],
                ftw_tags=["FORM_TAX_PRD", "SCH_A_TAX_PRD"],
                label_needles=["plan year ending", "tax period"],
            )
        )
        plan_name = self._first_field_value(
            fields,
            rule_keys=["form_5500_part_i_1a_plan_name", "schedule_a_part_iv_4a_plan_name"],
            ftw_tags=["PLAN_NAME0", "SCH_A_PLAN_NAME"],
            label_needles=["plan name"],
        )
        sponsor_name = self._first_field_value(
            fields,
            rule_keys=["form_5500_part_i_1d_plan_sponsor_name"],
            ftw_tags=["SPONSOR_DFE_NAME0", "SCH_A_SPONSOR_NAME"],
            label_needles=["plan sponsor name", "sponsor name"],
        )
        sponsor_address = self._first_field_value(
            fields,
            rule_keys=["form_5500_part_i_1f_plan_sponsor_address"],
            ftw_tags=["SPONS_DFE_MAIL_STR_ADDRESS"],
            label_needles=["plan sponsor address", "sponsor address", "mailing address"],
        )
        company_state = self._state_from_address(sponsor_address)
        company_name_candidates = self._filing_company_name_candidates(filing)
        for value in [sponsor_name, plan_name]:
            cleaned = self._clean_company_name_candidate(value)
            if cleaned and cleaned not in company_name_candidates:
                company_name_candidates.append(cleaned)
        return {
            "company_employer_id": sponsor_ein,
            "plan_number": plan_number,
            "year": year or get_settings().ftwlink_sandbox_year,
            "plan_name": plan_name,
            "sponsor_name": sponsor_name,
            "company_state": company_state,
            "company_name_candidates": company_name_candidates,
        }

    def _filing_company_name_candidates(self, filing) -> list[str]:
        if not filing:
            return []
        candidates: list[str] = []
        package_documents = getattr(filing, "package_documents", None) or []
        for document in package_documents:
            for key in ["client_name", "client", "company_name", "folder_name", "sharefile_folder_name"]:
                cleaned = self._clean_company_name_candidate(document.get(key))
                if cleaned and cleaned not in candidates:
                    candidates.append(cleaned)
            for key in ["sharefile_path", "folder_path"]:
                for part in re.split(r"[\\/>\|]+", str(document.get(key) or "")):
                    cleaned = self._clean_company_name_candidate(part)
                    if self._looks_like_company_name(cleaned) and cleaned not in candidates:
                        candidates.append(cleaned)
        return candidates

    def _clean_company_name_candidate(self, value: object) -> str | None:
        text = str(value or "").strip()
        if not text:
            return None
        if re.search(r"\.(pdf|docx?|xlsx?|csv|txt)$", text, flags=re.IGNORECASE):
            return None
        text = re.sub(r"\s*\((?:test|prod|production|sandbox|dev|development)\)\s*$", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s+", " ", text).strip(" -_/")
        return text or None

    def _state_from_address(self, value: object) -> str | None:
        text = str(value or "").upper()
        if not text:
            return None
        states = {
            "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "IA", "ID", "IL", "IN", "KS",
            "KY", "LA", "MA", "MD", "ME", "MI", "MN", "MO", "MS", "MT", "NC", "ND", "NE", "NH", "NJ", "NM",
            "NV", "NY", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VA", "VT", "WA", "WI",
            "WV", "WY", "DC",
        }
        tokens = re.findall(r"\b[A-Z]{2}\b", text)
        for token in reversed(tokens):
            if token in states:
                return token
        return None

    def _looks_like_company_name(self, value: str | None) -> bool:
        if not value:
            return False
        lowered = value.lower()
        if lowered in {"shared folders", "5500 filing", "schedule a", "items", "people"}:
            return False
        if re.fullmatch(r"\d{4}\s+filing", lowered):
            return False
        company_tokens = [" inc", " llc", " corp", " company", " center", " council", " health", " dental", " group"]
        return any(token in lowered for token in company_tokens)

    def _company_name_candidates(self, lookup: FTWilliamsPlanLookup) -> list[str]:
        candidates: list[str] = []
        for value in [lookup.sponsor_name, *lookup.company_name_candidates, lookup.plan_name]:
            cleaned = self._clean_company_name_candidate(value)
            if not cleaned:
                continue
            for candidate in self._company_name_variants(cleaned):
                if candidate not in candidates:
                    candidates.append(candidate)
        return candidates[:8]

    def _company_name_variants(self, value: str) -> list[str]:
        variants = [value]
        no_punctuation = re.sub(r"[,.]", "", value)
        no_punctuation = re.sub(r"\s+", " ", no_punctuation).strip()
        if no_punctuation and no_punctuation not in variants:
            variants.append(no_punctuation)
        without_suffix = re.sub(
            r"\s+(?:incorporated|inc|llc|l\.l\.c|corp|corporation|co|company)\.?$",
            "",
            value,
            flags=re.IGNORECASE,
        ).strip(" ,.")
        if without_suffix and without_suffix not in variants:
            variants.append(without_suffix)
        return variants

    def _saved_mapping_company_key(self, value: object) -> str:
        cleaned = self._clean_company_name_candidate(value)
        if not cleaned:
            return ""
        cleaned = re.sub(
            r"\s+(?:test|demo|prod|production|sandbox|dev|development)\s*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        ignored = {
            "the",
            "llc",
            "inc",
            "incorporated",
            "corp",
            "corporation",
            "co",
            "company",
            "employee",
            "employees",
            "benefit",
            "benefits",
            "plan",
            "plans",
            "health",
            "welfare",
            "group",
        }
        tokens = [token for token in re.findall(r"[a-z0-9]+", cleaned.casefold()) if token not in ignored]
        return " ".join(tokens)

    async def _verified_saved_plan_mappings_for_lookup(
        self,
        lookup: FTWilliamsPlanLookup,
        repo,
    ) -> list[FTWilliamsPlanMapping]:
        candidate_keys = {
            self._saved_mapping_company_key(value)
            for value in [*lookup.company_name_candidates, lookup.sponsor_name, lookup.plan_name]
        }
        candidate_keys.discard("")
        if not candidate_keys:
            return []

        mappings = await repo.list_ftwilliams_plan_mappings(self._normalize_year(lookup.year))
        matches: list[FTWilliamsPlanMapping] = []
        seen: set[tuple[str, str, str]] = set()
        for mapping in mappings:
            mapping_identity = self._identity_from_mapping(mapping)
            if not (
                mapping.browser_mapping_confirmed
                and mapping.ftw_browser_customer_id
                and mapping.ftw_browser_plan_id
                and self._has_plan_identity(mapping_identity)
            ):
                continue
            mapping_keys = {
                self._saved_mapping_company_key(mapping.sponsor_name),
                self._saved_mapping_company_key(mapping.plan_name),
            }
            mapping_keys.discard("")
            if not candidate_keys.intersection(mapping_keys):
                continue
            identity = (
                mapping.company_employer_id,
                mapping.plan_number,
                mapping.plan_name_key or "",
            )
            if identity not in seen:
                seen.add(identity)
                matches.append(mapping)
        return matches

    def _filing_year_from_filing(self, filing, fields: list[ExtractedField]) -> str | None:
        if not filing:
            return None
        package_documents = getattr(filing, "package_documents", None) or []
        document_years = [year for document in package_documents
                          if (year := self._normalize_year(str(document.get("filing_year") or "")))]
        if len(set(document_years)) > 1:
            starts = {field.value for field in fields
                      if field.mapped_rule_key == "form_5500_part_i_6_plan_year_beginning_date"
                      and field.source_document_type == DocumentType.PLAN_WORKSHEET
                      and field.status == ExtractedFieldStatus.MATCHED and field.value}
            if len(starts) == 1:
                try:
                    start = normalize_ftw_update_value(FormType.FORM_5500, "PlanYearBeginDate", next(iter(starts)))
                except FTWPayloadValidationError:
                    start = ""
                year = self._normalize_year(start)
                if year in document_years:
                    return year
        if document_years:
            return document_years[0]
        for document in package_documents:
            path_parts = [
                str(document.get("sharefile_path") or ""),
                str(document.get("file_name") or ""),
            ]
            for part in path_parts:
                year = self._normalize_year(part)
                if year:
                    return year
        return None

    def _first_field_value(
        self,
        fields: list[ExtractedField],
        *,
        rule_keys: list[str],
        ftw_tags: list[str],
        label_needles: list[str],
    ) -> str | None:
        for rule_key in rule_keys:
            value = self._value_for_field(next((field for field in fields if field.mapped_rule_key == rule_key), None))
            if value:
                return value
        for tag in ftw_tags:
            value = self._value_for_field(next((field for field in fields if resolve_ftw_tag(field) == tag), None))
            if value:
                return value
        for field in fields:
            haystack = " ".join(
                [
                    field.mapped_label or "",
                    field.source_field_name or "",
                    field.ftw_field or "",
                    field.normalized_field_name or "",
                ]
            ).lower()
            if any(needle in haystack for needle in label_needles):
                value = self._value_for_field(field)
                if value:
                    return value
        return None

    def _value_for_field(self, field: ExtractedField | None) -> str | None:
        value = str((field.proposed_value if field else "") or (field.value if field else "") or "").strip()
        return value or None

    def _normalize_ein(self, value: str | None) -> str | None:
        digits = re.sub(r"\D", "", value or "")
        if len(digits) == 9:
            return f"{digits[:2]}-{digits[2:]}"
        return str(value or "").strip() or None

    def _normalize_ein_digits(self, value: str | None) -> str:
        return re.sub(r"\D", "", value or "")

    def _normalize_plan_number(self, value: str | None) -> str | None:
        match = re.search(r"\d{1,3}", value or "")
        if not match:
            return None
        return match.group(0).zfill(3)

    def _normalize_year(self, value: str | None) -> str | None:
        match = re.search(r"(19|20)\d{2}", value or "")
        return match.group(0) if match else None

    def _derived_customer_plan_identity(self, lookup: FTWilliamsPlanLookup) -> dict[str, str]:
        customer_id = self._normalize_ein(lookup.company_employer_id)
        plan_number = self._normalize_plan_number(lookup.plan_number)
        if not customer_id or not plan_number:
            return {}
        return {
            "customer_id": customer_id,
            "plan_id": f"{customer_id}{plan_number}",
        }

    def _plan_status_match(
        self,
        status: FTWilliamsStatusItem,
        lookup: FTWilliamsPlanLookup,
        derived_identity: dict[str, str],
    ) -> dict[str, str]:
        query_results = status.query_results or {}
        values = {
            "CustomerID": status.customer_id or derived_identity.get("customer_id") or "",
            "PlanID": status.plan_id or derived_identity.get("plan_id") or "",
            "FTWCustomerID": status.ftw_customer_id or "",
            "FTWPlanID": status.ftw_plan_id or "",
            "CompanyEmployerID": lookup.company_employer_id or "",
            "PlanNumber": query_results.get("PlanNumber") or lookup.plan_number or "",
            "PlanLine1": query_results.get("PlanLine1") or status.plan_name or lookup.plan_name or "",
            "CompanyName": lookup.sponsor_name or "",
        }
        return {key: value for key, value in values.items() if value}

    def _identity_from_mapping(self, mapping: FTWilliamsPlanMapping) -> dict[str, str]:
        identity = {
            "customer_id": mapping.customer_id,
            "plan_id": mapping.plan_id,
            "ftw_customer_id": mapping.ftw_customer_id,
            "ftw_plan_id": mapping.ftw_plan_id,
        }
        return {key: value for key, value in identity.items() if value}

    def _mapping_match(self, mapping: FTWilliamsPlanMapping) -> dict[str, str]:
        values = {
            "CustomerID": mapping.customer_id or "",
            "PlanID": mapping.plan_id or "",
            "FTWCustomerID": mapping.ftw_customer_id or "",
            "FTWPlanID": mapping.ftw_plan_id or "",
            "CompanyEmployerID": mapping.company_employer_id,
            "PlanNumber": mapping.plan_number,
            "PlanLine1": mapping.plan_name or "",
            "CompanyName": mapping.sponsor_name or "",
            "FTWBrowserCustomerID": mapping.ftw_browser_customer_id or "",
            "FTWBrowserPlanID": mapping.ftw_browser_plan_id or "",
            "BrowserMappingConfirmed": "true" if mapping.browser_mapping_confirmed else "false",
            "Source": mapping.source,
        }
        return {key: value for key, value in values.items() if value}

    def _manual_identity(self, payload: FTWilliamsManualMatchRequest) -> dict[str, str]:
        values = {
            "customer_id": payload.customer_id,
            "plan_id": payload.plan_id,
            "ftw_customer_id": payload.ftw_customer_id,
            "ftw_plan_id": payload.ftw_plan_id,
        }
        return {key: value.strip() for key, value in values.items() if value and value.strip()}

    def _manual_browser_identity(self, payload: FTWilliamsManualMatchRequest) -> tuple[str | None, str | None]:
        browser_customer_id = self._clean_identifier(payload.ftw_browser_customer_id)
        browser_plan_id = self._clean_identifier(payload.ftw_browser_plan_id)
        plan_url = self._clean_identifier(payload.ftw_plan_url)

        if plan_url:
            try:
                parsed = urlsplit(plan_url)
            except ValueError as exc:
                raise ValueError("Enter a valid FT Williams plan URL.") from exc
            host = (parsed.hostname or "").lower().rstrip(".")
            if (
                parsed.scheme != "https"
                or not (host == "ftwilliam.com" or host.endswith(".ftwilliam.com"))
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
            ):
                raise ValueError("The browser mapping URL must be a safe ftwilliam.com HTTPS plan URL.")

            parameters = parse_qs(parsed.query)
            parameters.update(parse_qs(parsed.fragment))
            plan_values = parameters.get("plan") or parameters.get("Plan") or []
            plan_parts = [part.strip() for part in str(plan_values[0] if plan_values else "").split(",")]
            if len(plan_parts) != 2 or not all(plan_parts):
                raise ValueError("The FT Williams plan URL must contain the browser customer and plan IDs.")
            url_customer_id, url_plan_id = plan_parts
            if browser_customer_id and browser_customer_id != url_customer_id:
                raise ValueError("The entered browser customer ID does not match the FT Williams plan URL.")
            if browser_plan_id and browser_plan_id != url_plan_id:
                raise ValueError("The entered browser plan ID does not match the FT Williams plan URL.")
            browser_customer_id, browser_plan_id = url_customer_id, url_plan_id

            url_year_values = parameters.get("Year") or parameters.get("year") or []
            url_year = self._normalize_year(url_year_values[0] if url_year_values else None)
            requested_year = self._normalize_year(payload.year)
            if url_year and requested_year and url_year != requested_year:
                raise ValueError("The FT Williams plan URL year does not match the selected filing year.")

        if bool(browser_customer_id) != bool(browser_plan_id):
            raise ValueError("Enter both FT Williams browser IDs, or paste the complete FT Williams plan URL.")
        return browser_customer_id, browser_plan_id

    @staticmethod
    def _clean_identifier(value: object) -> str | None:
        text = str(value or "").strip()
        return text or None

    @staticmethod
    def _plan_name_key(value: object) -> str:
        return normalize_compare_value(value)

    def _identity_from_review(self, review: FTWilliamsReview) -> dict[str, str]:
        identity = {
            "customer_id": review.customer_id,
            "plan_id": review.plan_id,
            "ftw_customer_id": review.ftw_customer_id,
            "ftw_plan_id": review.ftw_plan_id,
            "year": review.year,
        }
        if review.plan_lookup and review.plan_lookup.matched_identity:
            identity = {**identity, **review.plan_lookup.matched_identity}
        return {key: str(value) for key, value in identity.items() if value}

    def _current_query_identity_from_review(self, review: FTWilliamsReview) -> dict[str, str]:
        identity = self._identity_from_review(review)
        comparison_year = str(review.comparison_year or "").strip()
        if comparison_year:
            identity["year"] = comparison_year
        return identity

    def _review_current_values(self, review: FTWilliamsReview, form_type: FormType) -> dict[str, str]:
        values = {
            field.ftw_tag: field.current_value
            for field in review.fields
            if field.form_type == form_type and field.ftw_tag and field.current_value
        }
        if form_type != FormType.FORM_5500:
            return values

        # Older stored reviews only contain display summaries, not the complete
        # raw FTW response. Rehydrate the composite Form 5500 values so a local
        # field decision cannot make current values appear blank or create false
        # updates before the next explicit FTW refresh.
        for field in review.fields:
            if field.form_type != FormType.FORM_5500 or not field.current_value:
                continue
            rule_key = str(field.rule_key or "")
            selected = {
                item.strip().casefold()
                for item in str(field.current_value).split(",")
                if item.strip()
            }
            if rule_key == "form_5500_part_i_1f_plan_sponsor_address":
                values["SDAddressLine1"] = field.current_value
            elif rule_key == "form_5500_part_ii_9_plan_funding_arrangement":
                self._restore_indicator_summary(
                    values,
                    selected,
                    [
                        ("FundingInsuranceInd", "Insurance"),
                        ("FundingCdSection412Ind", "Code section 412(e)(3) insurance contracts"),
                        ("FundingTrustInd", "Trust"),
                        ("FundingGeneralAssetInd", "General assets of the sponsor"),
                    ],
                )
            elif rule_key == "form_5500_part_ii_10a_plan_benefit_arrangement":
                self._restore_indicator_summary(
                    values,
                    selected,
                    [
                        ("BenefitInsuranceInd", "Insurance"),
                        ("BenefitCdSection412Ind", "Code section 412(e)(3) insurance contracts"),
                        ("BenefitTrustInd", "Trust"),
                        ("BenefitGeneralAssetInd", "General assets of the sponsor"),
                    ],
                )
            elif rule_key == "form_5500_part_ii_10b_schedules_attached":
                self._restore_indicator_summary(
                    values,
                    selected,
                    [
                        ("SchRAttachedInd", "R"),
                        ("SchMBAttachedInd", "MB"),
                        ("SchSBAttachedInd", "SB"),
                        ("SchDCGAttachedInd", "DCG"),
                        ("SchMEPAttachedInd", "MEP"),
                        ("SchHAttachedInd", "H"),
                        ("SchIAttachedInd", "I"),
                        ("SchAAttachedInd", "A"),
                        ("SchCAttachedInd", "C"),
                        ("SchDAttachedInd", "D"),
                        ("SchGAttachedInd", "G"),
                    ],
                )
        return values

    @staticmethod
    def _restore_indicator_summary(
        values: dict[str, str],
        selected: set[str],
        indicators: list[tuple[str, str]],
    ) -> None:
        for tag, label in indicators:
            values[tag] = "1" if label.casefold() in selected else "0"

    def _plan_lookup_matches(self, matches: list[dict[str, str]], lookup: FTWilliamsPlanLookup) -> list[dict[str, str]]:
        if not matches:
            return []
        scored = [(self._plan_lookup_score(match, lookup), match) for match in matches]
        exact_matches = [match for score, match in scored if score >= 8]
        if exact_matches:
            return exact_matches
        partial_matches = [match for score, match in scored if score > 0]
        if partial_matches:
            return partial_matches if len(partial_matches) > 1 else [partial_matches[0]]
        non_conflicting = [match for score, match in scored if score >= 0]
        return non_conflicting if len(non_conflicting) == 1 else []

    def _plan_lookup_score(self, match: dict[str, str], lookup: FTWilliamsPlanLookup) -> int:
        score = 0
        match_year = self._normalize_year(
            match.get("PlanYear")
            or match.get("Year")
            or match.get("PlanYearEndDate")
            or match.get("FORM_TAX_PRD")
            or match.get("SCH_A_TAX_PRD")
        )
        lookup_year = self._normalize_year(lookup.year)
        if match_year and lookup_year:
            if match_year != lookup_year:
                return -100
            score += 2

        match_ein = self._normalize_ein_digits(
            match.get("CompanyEmployerID")
            or match.get("SPONS_DFE_EIN")
            or match.get("SCH_A_EIN")
        )
        lookup_ein = self._normalize_ein_digits(lookup.company_employer_id)
        if match_ein and lookup_ein and match_ein == lookup_ein:
            score += 4

        match_plan_number = self._normalize_plan_number(
            match.get("PlanNumber")
            or match.get("SPONS_DFE_PN")
            or match.get("SCH_A_PLAN_NUM")
        )
        if match_plan_number and lookup.plan_number and match_plan_number == lookup.plan_number:
            score += 4

        match_plan_name = normalize_compare_value(
            match.get("PlanLine1")
            or match.get("PlanName")
            or match.get("PLAN_NAME0")
            or match.get("SCH_A_PLAN_NAME")
        )
        lookup_plan_name = normalize_compare_value(lookup.plan_name)
        if lookup_plan_name:
            if not match_plan_name or match_plan_name != lookup_plan_name:
                return -100
            score += 3

        match_company_name = normalize_compare_value(
            match.get("CompanyName")
            or match.get("CompanyLine1")
            or match.get("SponsorName")
            or match.get("SPONSOR_DFE_NAME0")
            or match.get("SCH_A_SPONSOR_NAME")
        )
        for candidate in self._company_name_candidates(lookup):
            candidate_name = normalize_compare_value(candidate)
            if candidate_name and match_company_name and (
                candidate_name in match_company_name or match_company_name in candidate_name
            ):
                score += 2
                break
        return score

    @staticmethod
    def _plan_names_differ_by_dba(first: str | None, second: str | None) -> bool:
        names = (normalize_compare_value(first), normalize_compare_value(second))
        for alias_name, legal_name in (names, names[::-1]):
            parts = re.split(r"\s+(?:dba|d b a|d/b/a|doing business as)\s+", alias_name)
            if len(parts) != 2:
                continue
            prefix, trade_and_plan = parts
            if len(prefix.split()) < 2 or not legal_name.startswith(prefix + " "):
                continue
            plan = legal_name[len(prefix) + 1:]
            if len(plan.split()) >= 2 and plan.endswith(" plan") and trade_and_plan.endswith(" " + plan):
                return True
        return False

    def _plan_ids_probe_score(self, match: dict[str, str], lookup: FTWilliamsPlanLookup) -> int:
        """Rank batch identifiers using only metadata available before a plan query."""
        candidate_plan_name = (
            match.get("PlanLine1")
            or match.get("PlanName")
            or match.get("PLAN_NAME0")
            or match.get("SCH_A_PLAN_NAME")
        )
        if candidate_plan_name:
            score = self._plan_lookup_score(match, lookup)
        else:
            # Older PlanIDs_Batch responses expose only identifiers. Preserve
            # their neutral ranking so a PlanData probe can fetch and verify
            # the exact name; never accept them directly without that probe.
            score = self._plan_lookup_score({**match, "PlanLine1": lookup.plan_name or ""}, lookup)
            if lookup.plan_name:
                score -= 3
        candidate_text = normalize_compare_value(
            " ".join(
                str(match.get(key) or "")
                for key in ["CustomerID", "PlanID", "CompanyName", "CompanyLine1", "PlanName", "PlanLine1"]
            )
        )
        if not candidate_text:
            return score

        generic_words = {
            "AND", "BENEFIT", "BENEFITS", "COMPANY", "CORP", "CORPORATION", "HEALTH",
            "INC", "INSURANCE", "LLC", "LTD", "PLAN", "SERVICES", "THE", "WELFARE",
        }
        lookup_text = " ".join(
            filter(
                None,
                [lookup.plan_name, lookup.sponsor_name, *self._company_name_candidates(lookup)],
            )
        ).upper()
        lookup_words = {
            word.casefold()
            for word in re.findall(r"[A-Z0-9]+", lookup_text)
            if len(word) >= 4 and word not in generic_words
        }
        score += 2 * sum(1 for word in lookup_words if word in candidate_text)
        return score

    def _identity_from_lookup_match(self, match: dict[str, str]) -> dict:
        identity = {
            "customer_id": match.get("CustomerID"),
            "plan_id": match.get("PlanID"),
            "ftw_customer_id": match.get("FTWCustomerID"),
            "ftw_plan_id": match.get("FTWPlanID"),
        }
        return {key: value for key, value in identity.items() if value}

    def _merge_plan_lookup_identity(self, base: dict, lookup: FTWilliamsPlanLookup) -> dict:
        merged: dict[str, str] = {}
        if base.get("customer_id") and base.get("plan_id"):
            merged["customer_id"] = base["customer_id"]
            merged["plan_id"] = base["plan_id"]
        if base.get("ftw_customer_id") and base.get("ftw_plan_id"):
            merged["ftw_customer_id"] = base["ftw_customer_id"]
            merged["ftw_plan_id"] = base["ftw_plan_id"]
        if base.get("year"):
            merged["year"] = base["year"]
        match_identity = lookup.matched_identity or {}
        if match_identity.get("customer_id") and match_identity.get("plan_id"):
            merged["customer_id"] = match_identity["customer_id"]
            merged["plan_id"] = match_identity["plan_id"]
        if match_identity.get("ftw_customer_id") and match_identity.get("ftw_plan_id"):
            merged["ftw_customer_id"] = match_identity["ftw_customer_id"]
            merged["ftw_plan_id"] = match_identity["ftw_plan_id"]
        if lookup.year:
            merged["year"] = lookup.year
        return merged

    def _current_query_payload_identity(self, base: dict, lookup: FTWilliamsPlanLookup) -> dict:
        merged: dict[str, str] = {}
        if base.get("customer_id") and base.get("plan_id"):
            merged["customer_id"] = base["customer_id"]
            merged["plan_id"] = base["plan_id"]
        if base.get("ftw_customer_id") and base.get("ftw_plan_id"):
            merged["ftw_customer_id"] = base["ftw_customer_id"]
            merged["ftw_plan_id"] = base["ftw_plan_id"]
        if base.get("year"):
            merged["year"] = base["year"]

        if lookup.status == FTWilliamsPlanLookupStatus.MATCHED:
            match_identity = lookup.matched_identity or {}
            if match_identity.get("customer_id") and match_identity.get("plan_id"):
                merged["customer_id"] = match_identity["customer_id"]
                merged["plan_id"] = match_identity["plan_id"]
            if match_identity.get("ftw_customer_id") and match_identity.get("ftw_plan_id"):
                merged["ftw_customer_id"] = match_identity["ftw_customer_id"]
                merged["ftw_plan_id"] = match_identity["ftw_plan_id"]

        if lookup.year:
            merged["year"] = lookup.year
        return merged

    def _has_current_query_inputs(self, identity: dict) -> bool:
        return bool(identity.get("year")) and self._has_plan_identity(identity)

    @staticmethod
    def _query_state(
        *,
        attempted: bool,
        success: bool,
        bring_forward_required: bool,
        plan_lookup: FTWilliamsPlanLookup,
        form_5500_missing: bool = False,
    ) -> FTWilliamsQueryState:
        if bring_forward_required:
            if form_5500_missing:
                return FTWilliamsQueryState.FORM_5500_MISSING
            return FTWilliamsQueryState.SCHEDULE_A_MISSING
        if success:
            return FTWilliamsQueryState.MATCHED
        if not attempted:
            return FTWilliamsQueryState.NOT_QUERIED
        if plan_lookup.status in {
            FTWilliamsPlanLookupStatus.MISSING_IDENTIFIERS,
            FTWilliamsPlanLookupStatus.FOUND_NO_FTW_IDS,
            FTWilliamsPlanLookupStatus.MULTIPLE_MATCHES,
            FTWilliamsPlanLookupStatus.NOT_FOUND,
        }:
            return FTWilliamsQueryState.PLAN_MATCH_REQUIRED
        return FTWilliamsQueryState.QUERY_FAILED

    def _has_plan_identity(self, identity: dict) -> bool:
        return bool(identity.get("customer_id") and identity.get("plan_id")) or bool(
            identity.get("ftw_customer_id") and identity.get("ftw_plan_id")
        )

    def _ftw_plan_page_url(self, identity: dict, target_year: str | None) -> str:
        default_template = (
            "https://ftwilliam.com/cgi-bin/index.cgi?"
            "#go=iframe&page=/cgi-bin/PlanDoc2.cgi&PerformDoc5500=1&"
            "plan={ftw_browser_customer_id},{ftw_browser_plan_id}&Year={year}"
        )
        template = (get_settings().ftw_plan_page_url_template or default_template).strip()
        values = {
            "customer_id": quote(str(identity.get("customer_id") or ""), safe=""),
            "plan_id": quote(str(identity.get("plan_id") or ""), safe=""),
            "ftw_customer_id": quote(str(identity.get("ftw_customer_id") or ""), safe=""),
            "ftw_plan_id": quote(str(identity.get("ftw_plan_id") or ""), safe=""),
            "ftw_browser_customer_id": quote(str(identity.get("ftw_browser_customer_id") or ""), safe=""),
            "ftw_browser_plan_id": quote(str(identity.get("ftw_browser_plan_id") or ""), safe=""),
            "year": quote(str(target_year or identity.get("year") or ""), safe=""),
        }
        required_placeholders = {"{ftw_browser_customer_id}", "{ftw_browser_plan_id}", "{year}"}
        if not required_placeholders.issubset(set(re.findall(r"\{[^{}]+\}", template))):
            return ""
        if not (values["ftw_browser_customer_id"] and values["ftw_browser_plan_id"] and values["year"]):
            return ""
        try:
            url = template.format(**values)
            parsed = urlsplit(url)
            host = (parsed.hostname or "").lower().rstrip(".")
            fragment = parse_qs(parsed.fragment, keep_blank_values=True)
            expected_plan = f"{values['ftw_browser_customer_id']},{values['ftw_browser_plan_id']}"
            if (
                parsed.scheme != "https"
                or (host != "ftwilliam.com" and not host.endswith(".ftwilliam.com"))
                or parsed.username
                or parsed.password
                or parsed.port not in {None, 443}
                or parsed.path != "/cgi-bin/index.cgi"
                or fragment.get("go") != ["iframe"]
                or fragment.get("page") != ["/cgi-bin/PlanDoc2.cgi"]
                or fragment.get("PerformDoc5500") != ["1"]
                or fragment.get("plan") != [expected_plan]
                or fragment.get("Year") != [values["year"]]
            ):
                return ""
            return url
        except (KeyError, ValueError):
            return ""

    def _build_update_receipt(
        self,
        review: FTWilliamsReview,
        *,
        sent_form_5500: bool,
        sent_schedule_a: bool,
        created_schedule_a: bool,
    ) -> FTWilliamsUpdateReceipt:
        if sent_form_5500 and sent_schedule_a:
            action = (
                "FORM_5500_UPDATED_AND_SCHEDULE_A_CREATED"
                if created_schedule_a
                else "FORM_5500_AND_SCHEDULE_A_UPDATED"
            )
        elif sent_schedule_a:
            action = "SCHEDULE_A_CREATED" if created_schedule_a else "SCHEDULE_A_UPDATED"
        else:
            action = "FORM_5500_UPDATED"

        schedule_match = dict(review.schedule_a_match or {})
        seq_no = str(schedule_match.get("ftw_seq_no") or review.ftw_seq_no or "").strip() or None
        schedule_record = next(
            (
                record
                for record in review.schedule_a_records or []
                if str(record.get("ftw_seq_no") or "").strip() == str(seq_no or "")
            ),
            {},
        )
        query_results = dict(schedule_record.get("query_results") or {})

        def first_text(*values: object) -> str | None:
            return next((str(value).strip() for value in values if str(value or "").strip()), None)

        plan_lookup = review.plan_lookup
        plan_name = first_text(
            review.form_5500_current_values.get("PlanName"),
            review.form_5500_current_values.get("PLAN_NAME0"),
            review.form_5500_current_values.get("PlanLine1"),
            plan_lookup.plan_name if plan_lookup else None,
        )
        plan_number = first_text(
            review.form_5500_current_values.get("SponsDfePlanNum"),
            review.form_5500_current_values.get("PlanNumber"),
            plan_lookup.plan_number if plan_lookup else None,
        )
        return FTWilliamsUpdateReceipt(
            receipt_id=uuid4().hex,
            action=action,
            verified_at=datetime.utcnow(),
            year=first_text(review.year, review.comparison_year),
            ftw_seq_no=seq_no,
            schedule_desc=first_text(
                schedule_match.get("description"),
                query_results.get("ScheduleDesc"),
                query_results.get("SCHEDULE_DESC"),
            ),
            carrier_name=first_text(
                schedule_match.get("carrier"),
                schedule_record.get("carrier"),
                query_results.get("InsCarrierName"),
                query_results.get("INS_CARRIER_NAME"),
            ),
            carrier_ein=first_text(
                schedule_match.get("carrier_ein"),
                schedule_record.get("carrier_ein"),
                query_results.get("InsCarrierEIN"),
                query_results.get("INS_CARRIER_EIN"),
            ),
            contract_number=first_text(
                schedule_match.get("contract"),
                schedule_record.get("contract"),
                query_results.get("InsContractNum"),
                query_results.get("INS_CONTRACT_NUM"),
            ),
            plan_name=plan_name,
            plan_number=plan_number,
            ftw_plan_url=first_text(review.ftw_plan_url, self.plan_page_url_for_review(review)),
        )

    def plan_page_url_for_review(self, review: FTWilliamsReview) -> str:
        return self._ftw_plan_page_url(
            {
                **self._identity_from_review(review),
                "ftw_browser_customer_id": review.ftw_browser_customer_id,
                "ftw_browser_plan_id": review.ftw_browser_plan_id,
            },
            review.year,
        )

    def _query_payload_base(self) -> dict:
        settings = get_settings()
        return {
            "customer_id": settings.ftwlink_sandbox_customer_id,
            "plan_id": settings.ftwlink_sandbox_plan_id,
            "year": settings.ftwlink_sandbox_year,
            "ftw_customer_id": settings.ftwlink_sandbox_ftw_customer_id,
            "ftw_plan_id": settings.ftwlink_sandbox_ftw_plan_id,
        }

    def _identity_from_status(self, status: FTWilliamsStatusItem | None) -> dict:
        if not status:
            return {}
        identity = {
            "ftw_customer_id": status.ftw_customer_id,
            "ftw_plan_id": status.ftw_plan_id,
            "ftw_seq_no": status.ftw_seq_no,
            "customer_id": status.customer_id,
            "plan_id": status.plan_id,
        }
        return {key: value for key, value in identity.items() if value}

    def _has_fatal_plan_query_error(self, statuses: list[FTWilliamsStatusItem]) -> bool:
        fatal_error_codes = {"54", "56"}
        return any(str(status.error_code or "") in fatal_error_codes for status in statuses)

    def _status_error(self, statuses: list[FTWilliamsStatusItem], ignore_error_codes: set[str] | None = None) -> str | None:
        ignored = ignore_error_codes or set()
        counts: dict[str, int] = {}
        ordered_messages: list[str] = []
        for status in statuses:
            error_code = str(status.error_code or "")
            if not error_code or error_code == "0" or error_code in ignored:
                continue
            message = f"{status.type or 'FTW'} error {status.error_code}: {status.error_desc}"
            if message not in counts:
                ordered_messages.append(message)
                counts[message] = 0
            counts[message] += 1
        if not ordered_messages:
            return None
        return "; ".join(
            f"{message} (x{counts[message]})" if counts[message] > 1 else message
            for message in ordered_messages
        )
