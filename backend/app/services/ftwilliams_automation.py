import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from app.config import Settings, get_settings
from app.services.automatic_update_policy import (automatic_selection, unresolved_ordinary_fields, field_owner,
    POLICY_VERSION, schedule_prerequisites, schedule_target_error, contract_type_mismatch_requires_decision)
from app.models import (
    ExtractedField,
    ExtractedFieldStatus,
    Filing,
    FTWAutomationDecision,
    FTWAutomationStatus,
    FTWFieldDecision,
    FTWLocalAgentJobStatus,
    FTWilliamsPlanLookupStatus,
    FTWilliamsQueryState,
    FTWilliamsReview,
    FTWilliamsReviewStatus,
    FTWilliamsScheduleAMatchRequest,
    FormType,
    AuditLog,
)
from app.repositories import Repository, get_repository
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.ftwilliams_tags import resolve_ftw_tag, values_meaningfully_different
from app.services.question_11_policy import has_pending_question_11_update


_AUTOMATION_LOCKS: dict[str, asyncio.Lock] = {}


def automation_reset_values(settings: Settings, reason: str) -> dict:
    """Invalidate any prior automation result after source data changes."""
    enabled = settings.ftw_automation_enabled
    return {
        "automation_status": (
            FTWAutomationStatus.PROCESSING if enabled else FTWAutomationStatus.DISABLED
        ),
        "automation_reasons": [reason] if enabled else [],
        "automation_next_action": "QUERY_FTW_CURRENT" if enabled else None,
        "automation_policy_version": settings.ftw_automation_policy_version if enabled else None,
        "automation_last_evaluated_at": None,
        "automation_completed_at": None,
        "verified_update_count": None,
        "verified_update_at": None,
        "verified_update_action": None,
        "verified_receipt_id": None,
        "automation_run_id": None,
        "automation_bring_forward_approved_target_key": None,
        "automation_bring_forward_approved_at": None,
    }


@dataclass(frozen=True)
class FTWBringForwardResult:
    success: bool
    state: str
    message: str
    audit_path: str | None = None


class FTWAutomationPolicy:
    """One fail-closed decision point for straight-through FTW processing."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def evaluate(
        self,
        filing: Filing,
        review: FTWilliamsReview | None,
        fields: list[ExtractedField],
    ) -> FTWAutomationDecision:
        if not self.settings.ftw_automation_enabled:
            return FTWAutomationDecision(
                status=FTWAutomationStatus.DISABLED,
                eligible=False,
                reasons=["FT Williams automation is disabled; the established manual workflow remains active."],
                next_action="MANUAL_REVIEW",
                policy_version=self.settings.ftw_automation_policy_version,
            )

        if filing.schedule_a_group_ids or filing.schedule_a_grouping_state:
            return self._decision(FTWAutomationStatus.ACTION_NEEDED,False,
                ['Each Schedule A in this source package is evaluated independently.'],'EVALUATE_SOURCE_GROUPS')

        pending_question_11 = has_pending_question_11_update(review)
        unfinished = bool(review and (review.broker_updates_pending
            or any(f.changed and f.update_included for f in review.fields)
            or unresolved_ordinary_fields(review)
            or review.status in {FTWilliamsReviewStatus.UPDATE_FAILED, FTWilliamsReviewStatus.UPDATE_UNKNOWN}))
        if (filing.automation_status == FTWAutomationStatus.COMPLETED and filing.automation_completed_at
                and not pending_question_11 and not unfinished):
            return self._decision(
                FTWAutomationStatus.COMPLETED,
                True,
                ["This filing already completed a verified automation run."],
                None,
            )

        if (
            review
            and review.status == FTWilliamsReviewStatus.UPDATE_SENT
            and not pending_question_11
            and review.update_verification_attempted
            and review.update_verification_success is True
            and review.update_remaining_count == 0
            and review.update_progress != 'PARTIAL'
            and not unresolved_ordinary_fields(review)
            and not (review.plan_year_conflict and not review.plan_year_resolution)
            and not review.broker_updates_pending
            and not schedule_prerequisites(review)
        ):
            return self._decision(FTWAutomationStatus.COMPLETED, True, [], None)

        if review and review.status in {
            FTWilliamsReviewStatus.UPDATE_FAILED,
            FTWilliamsReviewStatus.UPDATE_UNKNOWN,
        }:
            return self._decision(
                FTWAutomationStatus.FAILED,
                False,
                [review.error_message or "The FT Williams update did not complete safely."],
                "RETRY_AFTER_CURRENT_QUERY",
            )

        if review is None or not review.current_query_sent:
            return self._decision(
                FTWAutomationStatus.PROCESSING,
                False,
                ["FT Williams current data has not been queried yet."],
                "QUERY_FTW_CURRENT",
            )

        target_error = self._test_target_error(review)
        if target_error:
            return self._decision(
                FTWAutomationStatus.DISABLED,
                False,
                [f"{target_error} The established manual workflow remains active."],
                "MANUAL_REVIEW",
            )

        if (
            not str(review.ftw_customer_id or "").strip()
            or not str(review.ftw_plan_id or "").strip()
            or not str(review.ftw_browser_customer_id or "").strip()
            or not str(review.ftw_browser_plan_id or "").strip()
        ):
            return self._action_needed(
                "The FT Williams lookup did not return a complete client and browser plan identity.",
                "RETRY_AFTER_CURRENT_QUERY",
            )

        if not review.current_year_exists and not review.bring_forward_required:
            return self._action_needed(
                "FT Williams did not confirm whether the current-year filing exists. Refresh the current data.",
                "RETRY_AFTER_CURRENT_QUERY",
            )

        if review.bring_forward_required:
            record_name = (
                "Form 5500" if review.query_state == FTWilliamsQueryState.FORM_5500_MISSING else "Schedule A"
            )
            from app.services.ftw_qa_guard import is_qa_scoped
            if is_qa_scoped(filing,self.settings):
                return self._action_needed('This QA run authorizes existing disposable records only; Bring Forward is not permitted.', 'RESOLVE_ISSUES')
            target_key = self.bring_forward_target_key(review)
            if (
                filing.automation_bring_forward_submitted_at
                and filing.automation_bring_forward_target_key == target_key
                and filing.automation_bring_forward_verified_at is None
            ):
                return self._action_needed(
                    "Bring Forward was submitted, but the current-year Schedule A is not visible through ftwLink yet. Re-query current data before attempting another browser action.",
                    "RETRY_AFTER_CURRENT_QUERY",
                )
            if self.settings.ftw_automation_bring_forward_enabled:
                if (
                    not self.settings.ftw_automation_auto_bring_forward_enabled
                    and (
                        filing.automation_bring_forward_approved_target_key != target_key
                        or filing.automation_bring_forward_approved_at is None
                    )
                ):
                    return self._action_needed(
                        "Confirm the exact FT Williams plan and year before Bring Forward runs.",
                        "CONFIRM_BRING_FORWARD",
                    )
                return self._decision(
                    FTWAutomationStatus.BRING_FORWARD_REQUIRED,
                    True,
                    [f"The current-year {record_name} is missing and must be brought forward."],
                    "AUTOMATE_BRING_FORWARD",
                )
            return self._action_needed(
                f"The current-year {record_name} is missing and automatic Bring Forward is disabled.",
                "MANUAL_BRING_FORWARD",
            )

        reasons: list[str] = []
        pending: list[str] = []
        if not review.configured:
            reasons.append("FT Williams is not configured.")
        if not review.current_query_success or review.current_query_complete is not True:
            reasons.append("The current FT Williams query is incomplete.")
        if review.query_state != FTWilliamsQueryState.MATCHED:
            reasons.append("The FT Williams client, plan, and year are not confirmed.")
        if not review.plan_lookup or review.plan_lookup.status != FTWilliamsPlanLookupStatus.MATCHED:
            reasons.append("The FT Williams plan lookup is not uniquely matched.")
        if review.plan_year_conflict and not review.plan_year_resolution:
            pending.append("The plan-year conflict needs a user decision.")
        pending.extend(schedule_prerequisites(review))
        automatic_merge = bool(review.schedule_a_broker_roster and review.schedule_a_broker_roster.write_strategy == 'MERGE')
        if not review.schedule_a_broker_match_complete and not automatic_merge:
            pending.append("Broker data has unresolved prerequisites; independent field changes can proceed.")
        if not automatic_merge and any(
            str(row.decision or "").strip().upper() == "REVIEW_REQUIRED"
            or any(
                str(result.status or "").strip().upper() == "ERROR"
                for result in row.validation_results
            )
            for row in review.schedule_a_broker_rows
        ):
            pending.append("One or more broker rows have blocking validation errors.")

        extracted_by_id = {str(field.id): field for field in fields if field.id}
        for comparison in review.fields:
            if field_owner(comparison) == 'BROKERS':
                continue
            extracted = extracted_by_id.get(str(comparison.field_id or ""))
            reviewer_confirmed = bool(
                extracted and extracted.status == ExtractedFieldStatus.EDITED
            )
            field_decision = comparison.decision
            if field_decision == FTWFieldDecision.WILL_UPDATE and not extracted:
                reasons.append(f'{comparison.label} has no extracted field record.')
            if comparison.validation_blocking or (
                field_decision == FTWFieldDecision.BLOCKED
                and comparison.update_included
            ):
                pending.append(f"{comparison.label} has a technical validation issue.")
            if field_decision == FTWFieldDecision.CONFLICT and not reviewer_confirmed:
                pending.append(f"{comparison.label} has conflicting extracted and FT Williams values.")
            if (
                field_decision == FTWFieldDecision.WILL_UPDATE
                and comparison.extraction_status == ExtractedFieldStatus.UNMAPPED
                and not reviewer_confirmed
            ):
                reasons.append(f"{comparison.label} is not mapped to a supported FT Williams field.")
            # Missing page/text alone is informational under the shared scalar
            # policy. Comparison/payload validation still enforces conflicts,
            # mappings, formats and destination identity; broker proof is separate.

        selected_ids, broker_selected = automatic_selection(review)
        changed_fields = [
            field
            for field in review.fields
            if field.changed
            and field.update_included
            and field.decision == FTWFieldDecision.WILL_UPDATE
            and field.field_id in selected_ids
        ]
        changed_forms = {field.form_type for field in changed_fields}
        broker_updates_needed = broker_selected
        # A verified no-op performs no vendor write. Edit permission is a
        # prerequisite for scalar or broker changes, not for recording that
        # the freshly queried destination already has the verified values.
        if (changed_fields or broker_updates_needed) and review.ftw_editable is not True:
            reasons.append("FT Williams has not confirmed that the filing is editable.")
        if broker_updates_needed:
            changed_forms.add(FormType.SCHEDULE_A)
        if FormType.FORM_5500 in changed_forms and not review.update_xml_5500:
            reasons.append("The safe Form 5500 update payload was not generated.")
        if FormType.SCHEDULE_A in changed_forms and not review.update_xml_schedule_a:
            reasons.append("The safe Schedule A replacement payload was not generated.")
        if FormType.SCHEDULE_A in changed_forms and not self.settings.ftwlink_schedule_a_updates_enabled:
            reasons.append(
                "Automatic Schedule A updates are disabled until full replacement preservation is verified."
            )
        if (
            FormType.SCHEDULE_A in changed_forms
            and self.settings.ftwlink_schedule_a_single_record_only
            and len(
                {
                    str(record.get("ftw_seq_no") or "").strip()
                    for record in review.schedule_a_records or []
                    if str(record.get("ftw_seq_no") or "").strip() and record.get("query_results")
                }
            ) != 1
        ):
            reasons.append(
                "Automatic Schedule A updates currently require exactly one current Schedule A record."
            )

        reasons = list(dict.fromkeys(reasons))
        if reasons:
            next_action = (
                "MANUAL_SCHEDULE_A_UPDATE"
                if FormType.SCHEDULE_A in changed_forms
                and not self.settings.ftwlink_schedule_a_updates_enabled
                else "RESOLVE_ISSUES"
            )
            return self._decision(
                FTWAutomationStatus.ACTION_NEEDED,
                False,
                reasons,
                next_action,
            )
        if not changed_fields and not broker_updates_needed and pending:
            return self._decision(FTWAutomationStatus.ACTION_NEEDED, False,
                                  list(dict.fromkeys(pending)), 'RESOLVE_ISSUES')
        if not changed_fields and not broker_updates_needed:
            skipped = (review.schedule_a_broker_roster.merge_actions if review.schedule_a_broker_roster else [])
            return self._decision(
                FTWAutomationStatus.COMPLETED,
                True,
                ["Usable updates are complete; unusable broker rows were skipped and existing entries preserved."
                 if any(a.get('action') == 'SKIPPED' for a in skipped) else
                 "FT Williams already matches the accepted values; no update is needed."],
                None,
            )
        next_action = (
            "AUTO_SEND"
            if self.settings.ftw_automation_auto_send_enabled
            else "MANUAL_SEND"
        )
        return self._decision(FTWAutomationStatus.SAFE_TO_SEND, True, [], next_action)

    @staticmethod
    def _broker_updates_needed(review: FTWilliamsReview) -> bool:
        roster = review.schedule_a_broker_roster
        if roster and roster.write_strategy == 'MERGE':
            return review.broker_updates_pending
        if (roster and roster.mode == 'REPLACE' and roster.state == 'VERIFIED_EMPTY'
                and roster.existing_count > 0 and roster.replacement_count == 0):
            return True
        rows = list(review.schedule_a_broker_rows or [])
        for match in review.schedule_a_broker_matches or []:
            if not match.resolved:
                continue
            if match.status == "AUTO_DEDUPLICATE":
                return True
            if match.status in {"CONFIRMED_NEW", "AUTO_NEW"}:
                return True
            if match.extracted_index < 0 or match.extracted_index >= len(rows):
                continue
            if not match.current_row:
                return True
            proposed = rows[match.extracted_index]
            for attribute, tag in (
                ("commission_total", "CommPdAmtXX"),
                ("fee_total", "FeesPdAmtXX"),
                ("organization_code", "CodeXX"),
            ):
                proposed_value = getattr(proposed, attribute)
                current_value = getattr(match.current_row, attribute)
                if str(proposed_value or "").strip() and values_meaningfully_different(
                    current_value,
                    proposed_value,
                    tag=tag,
                ):
                    return True
        return False

    @staticmethod
    def _contract_type_mismatch_requires_decision(review: FTWilliamsReview) -> bool:
        return contract_type_mismatch_requires_decision(review)

    def _schedule_match_error(self, review: FTWilliamsReview) -> str | None:
        return schedule_target_error(review)

    def _test_target_error(self, review: FTWilliamsReview) -> str | None:
        settings = self.settings
        configured_targets: list[tuple[str, str, str]] = []
        account_scoped_targets: list[tuple[str, str]] = []
        try:
            allowed_targets = json.loads(settings.ftw_automation_allowed_targets_json or "[]")
        except (TypeError, ValueError):
            allowed_targets = []
        if isinstance(allowed_targets, list):
            for target in allowed_targets:
                if not isinstance(target, dict):
                    continue
                customer_id = str(target.get("ftw_customer_id") or "").strip()
                plan_id = str(target.get("ftw_plan_id") or "").strip()
                expected_account = str(target.get("expected_account") or "").strip()
                if customer_id == "*" and plan_id == "*" and expected_account:
                    account_scoped_targets.append(
                        (expected_account, self._year(target.get("year")))
                    )
                    continue
                if customer_id and plan_id:
                    configured_targets.append(
                        (customer_id, plan_id, self._year(target.get("year")))
                    )
        if settings.ftwlink_sandbox_ftw_customer_id and settings.ftwlink_sandbox_ftw_plan_id:
            configured_targets.append(
                (
                    str(settings.ftwlink_sandbox_ftw_customer_id),
                    str(settings.ftwlink_sandbox_ftw_plan_id),
                    self._year(settings.ftwlink_sandbox_year_end),
                )
            )
        if settings.ftwlink_sandbox_customer_id and settings.ftwlink_sandbox_plan_id:
            configured_targets.append(
                (
                    str(settings.ftwlink_sandbox_customer_id),
                    str(settings.ftwlink_sandbox_plan_id),
                    self._year(settings.ftwlink_sandbox_year),
                )
            )
        if not configured_targets and not account_scoped_targets:
            return "No FT Williams demo customer, plan, and year allowlist is configured."

        review_year = self._year(review.year)
        auto_verified_browser_mapping = bool(
            settings.ftw_local_agent_enabled
            and review.plan_lookup
            and review.plan_lookup.status == FTWilliamsPlanLookupStatus.MATCHED
            and str(review.ftw_customer_id or "").strip()
            and str(review.ftw_plan_id or "").strip()
            and str(review.ftw_browser_customer_id or "").strip().casefold()
            == str(review.ftw_customer_id or "").strip().casefold()
            and str(review.ftw_browser_plan_id or "").strip().casefold()
            == str(review.ftw_plan_id or "").strip().casefold()
        )
        if auto_verified_browser_mapping:
            configured_account = str(settings.ftw_local_agent_expected_account or "").strip()
            for expected_account, expected_year in account_scoped_targets:
                if (
                    configured_account.casefold() == expected_account.casefold()
                    and (not expected_year or review_year == expected_year)
                ):
                    return None

        review_targets = [
            (str(review.ftw_customer_id or ""), str(review.ftw_plan_id or ""), self._year(review.year)),
            (str(review.customer_id or ""), str(review.plan_id or ""), self._year(review.year)),
            (
                str(review.ftw_browser_customer_id or ""),
                str(review.ftw_browser_plan_id or ""),
                self._year(review.year),
            ),
        ]
        for expected_customer, expected_plan, expected_year in configured_targets:
            for customer, plan, year in review_targets:
                if (
                    customer.casefold() == expected_customer.casefold()
                    and plan.casefold() == expected_plan.casefold()
                    and (not expected_year or year == expected_year)
                ):
                    return None
        return "This filing is outside the configured FT Williams demo-plan allowlist."

    @classmethod
    def bring_forward_target_key(cls, review: FTWilliamsReview) -> str:
        return "|".join(
            [
                str(review.ftw_browser_customer_id or "").strip().casefold(),
                str(review.ftw_browser_plan_id or "").strip().casefold(),
                cls._year(review.year),
            ]
        )

    @staticmethod
    def _year(value: object) -> str:
        matches = re.findall(r"(?:19|20)\d{2}", str(value or ""))
        return matches[-1] if matches else str(value or "").strip()

    def _action_needed(self, reason: str, next_action: str = "RESOLVE_ISSUES") -> FTWAutomationDecision:
        return self._decision(FTWAutomationStatus.ACTION_NEEDED, False, [reason], next_action)

    def _decision(
        self,
        status: FTWAutomationStatus,
        eligible: bool,
        reasons: list[str],
        next_action: str | None,
    ) -> FTWAutomationDecision:
        return FTWAutomationDecision(
            status=status,
            eligible=eligible,
            reasons=reasons,
            next_action=next_action,
            policy_version=self.settings.ftw_automation_policy_version,
        )


class FTWAutomationService:
    """Coordinates optional automation while delegating all writes to the proven FTW service."""

    def __init__(
        self,
        *,
        repo: Repository | None = None,
        review_service: FTWilliamsReviewService | None = None,
        bring_forward_agent=None,
        local_agent_service=None,
        settings: Settings | None = None,
    ):
        self.repo = repo or get_repository()
        self.settings = settings or get_settings()
        self.policy = FTWAutomationPolicy(self.settings)
        self.review_service = review_service or FTWilliamsReviewService()
        if local_agent_service is None and self.settings.ftw_local_agent_enabled:
            from app.services.ftwilliams_local_agent_jobs import FTWLocalAgentService

            local_agent_service = FTWLocalAgentService(repo=self.repo, settings=self.settings)
        self.local_agent_service = local_agent_service
        if (
            bring_forward_agent is None
            and self.settings.ftw_automation_bring_forward_enabled
            and not self.settings.ftw_local_agent_enabled
        ):
            from app.services.ftwilliams_browser import PlaywrightFTWBringForwardAgent

            bring_forward_agent = PlaywrightFTWBringForwardAgent(self.settings)
        self.bring_forward_agent = bring_forward_agent

    async def run(
        self,
        filing_id: str,
        *,
        review: FTWilliamsReview | None = None,
    ) -> FTWAutomationDecision:
        filing=await self.repo.get_filing(filing_id)
        if filing and filing.schedule_a_group_ids:
            from app.services.schedule_a_group_workflow import run_group_automation
            return await run_group_automation(self,filing)
        if filing and filing.schedule_a_parent_filing_id:
            from app.services.schedule_a_group_workflow import assert_group_current
            await assert_group_current(filing,self.repo)
        validation_run = await self.repo.validation_hold_for_filing(filing_id)
        if validation_run:
            filing = await self.repo.get_filing(filing_id)
            if not filing:
                raise ValueError("Filing not found.")
            current = review or await self.repo.get_ftwilliams_review(filing_id)
            fields = await self.repo.list_fields(filing_id)
            decision = self.policy.evaluate(filing, current, fields)
            decision = decision.model_copy(update={"next_action": "VALIDATION_ONLY"})
            if filing.automation_status != FTWAutomationStatus.COMPLETED:
                await self._persist_decision(filing_id, decision, run_id=filing.automation_run_id or str(uuid4()))
            return decision
        lease_id = str(uuid4())
        acquired = await self.repo.try_acquire_automation_lease(
            filing_id,
            lease_id,
            self.settings.ftw_automation_lease_seconds,
        )
        if not acquired:
            return self.policy._decision(
                FTWAutomationStatus.PROCESSING,
                False,
                ["Another automation worker is already processing this filing."],
                "WAIT_FOR_ACTIVE_RUN",
            )
        review = review or await self.repo.get_ftwilliams_review(filing_id)
        plan_key = self._plan_lease_key(review)
        plan_lease_acquired = False
        plan_heartbeat = None
        try:
            if plan_key:
                wait_attempts = max(
                    1,
                    int(self.settings.ftw_automation_lease_seconds / 2),
                )
                for attempt in range(wait_attempts):
                    plan_lease_acquired = await self.repo.try_acquire_ftw_plan_lease(
                        plan_key,
                        lease_id,
                        self.settings.ftw_automation_lease_seconds,
                    )
                    if plan_lease_acquired:
                        break
                    if attempt + 1 < wait_attempts:
                        await asyncio.sleep(2)
                if not plan_lease_acquired:
                    return self.policy._decision(
                        FTWAutomationStatus.PROCESSING,
                        False,
                        ["Another automation worker is updating this FT Williams plan year."],
                        "WAIT_FOR_ACTIVE_RUN",
                    )
                from app.services.ftw_send_operations import renew_plan_lease
                plan_heartbeat = asyncio.create_task(renew_plan_lease(self.repo,plan_key,lease_id,
                    self.settings.ftw_automation_lease_seconds,asyncio.current_task()))
            if filing and filing.schedule_a_parent_filing_id and (
                filing.automation_status != FTWAutomationStatus.COMPLETED or has_pending_question_11_update(review)
            ):
                # A parent's previews can all predate its first child's write.
                # Refresh each child after obtaining the shared plan lease;
                # its own normal pre-send query still detects later changes.
                try:
                    refreshed = await self.review_service.prepare_review(
                        filing_id, send_queries=True, reuse_current_snapshot=False,
                    )
                except Exception as exc:
                    return await self._stop_safely(
                        filing_id, run_id=filing.automation_run_id or lease_id,
                        reason=f"The Schedule A group's current data could not be refreshed: {exc}",
                        next_action="RETRY_AFTER_CURRENT_QUERY", audit_event="FTW_GROUP_CURRENT_REFRESH_FAILED",
                    )
                if self._plan_lease_key(refreshed) != plan_key:
                    return await self._stop_safely(
                        filing_id, run_id=filing.automation_run_id or lease_id,
                        reason="The Schedule A group's plan identity changed during refresh. Re-evaluate the confirmed destination before updating.",
                        next_action="RETRY_AFTER_CURRENT_QUERY", audit_event="FTW_GROUP_PLAN_IDENTITY_CHANGED",
                    )
                review = refreshed
            decision = await self._run_with_process_lock(filing_id, review=review)
            if (self.settings.ftw_attachment_count_sync_enabled and self.settings.ftw_automation_enabled
                    and self.settings.ftw_automation_auto_send_enabled
                    and decision.status in {FTWAutomationStatus.COMPLETED, FTWAutomationStatus.SAFE_TO_SEND, FTWAutomationStatus.ACTION_NEEDED}):
                await self.review_service.maintain_attachment_count(
                    filing_id, repo=self.repo, settings=self.settings,
                    owned_plan_key=plan_key if plan_lease_acquired else None,
                    owned_plan_lease_id=lease_id if plan_lease_acquired else None,
                )
            return decision
        except asyncio.CancelledError as exc:
            if not exc.args or exc.args[0] != 'send-operation-lease-lost':
                raise
            asyncio.current_task().uncancel()
            return await self._stop_safely(filing_id,run_id=lease_id,
                reason='The exclusive plan update lease was lost. Refresh FT Williams before resuming.',
                next_action='RETRY_AFTER_CURRENT_QUERY',audit_event='FTW_AUTOMATION_PLAN_LEASE_LOST')
        finally:
            if plan_heartbeat:
                plan_heartbeat.cancel()
                await asyncio.gather(plan_heartbeat,return_exceptions=True)
            if plan_key and plan_lease_acquired:
                await self.repo.release_ftw_plan_lease(plan_key, lease_id)
            await self.repo.release_automation_lease(filing_id, lease_id)

    @staticmethod
    def _plan_lease_key(review: FTWilliamsReview | None) -> str | None:
        if review is None:
            return None
        customer_id = str(
            review.ftw_browser_customer_id
            or review.ftw_customer_id
            or review.customer_id
            or ""
        ).strip()
        plan_id = str(
            review.ftw_browser_plan_id
            or review.ftw_plan_id
            or review.plan_id
            or ""
        ).strip()
        year = str(review.year or review.comparison_year or "").strip()
        if not customer_id or not plan_id or not year:
            return None
        return f"{customer_id.casefold()}|{plan_id.casefold()}|{year}"

    async def _run_with_process_lock(
        self,
        filing_id: str,
        *,
        review: FTWilliamsReview | None = None,
    ) -> FTWAutomationDecision:
        lock = _AUTOMATION_LOCKS.setdefault(str(filing_id), asyncio.Lock())
        async with lock:
            filing = await self.repo.get_filing(filing_id)
            if not filing:
                raise ValueError("Filing not found")
            fields = await self.repo.list_fields(filing_id)
            stored_review = await self.repo.get_ftwilliams_review(filing_id)
            # A callback may carry the pre-send comparison. Once completed,
            # durable preparation/readback owns the remaining-work decision.
            active_review = (stored_review if filing.automation_status == FTWAutomationStatus.COMPLETED and stored_review
                             else review or stored_review)
            active_review = await self._auto_select_new_schedule_a(
                filing_id,
                active_review,
                fields,
            )
            decision = self.policy.evaluate(filing, active_review, fields)
            run_id = filing.automation_run_id or str(uuid4())
            await self._persist_decision(filing_id, decision, run_id=run_id)
            await self.repo.add_audit(
                AuditLog(
                    filing_id=filing_id,
                    event="FTW_AUTOMATION_EVALUATED",
                    message="FT Williams automation policy evaluated the filing.",
                    details={
                        "status": decision.status.value,
                        "eligible": decision.eligible,
                        "reasons": decision.reasons,
                        "next_action": decision.next_action,
                        "policy_version": decision.policy_version,
                        "run_id": run_id,
                    },
                )
            )

            if decision.status == FTWAutomationStatus.BRING_FORWARD_REQUIRED:
                if active_review.query_state == FTWilliamsQueryState.FORM_5500_MISSING:
                    try:
                        prior_year_verified = await self.review_service.confirm_prior_year_form_5500(active_review)
                    except Exception:
                        prior_year_verified = False
                    if not prior_year_verified:
                        return await self._stop_safely(
                            filing_id,
                            run_id=run_id,
                            reason="FT Williams did not verify a prior-year Form 5500 for this EIN and plan number.",
                            next_action="RETRY_AFTER_CURRENT_QUERY",
                            audit_event="FTW_BRING_FORWARD_PRIOR_YEAR_UNVERIFIED",
                        )
                if self.settings.ftw_local_agent_enabled and self.local_agent_service is not None:
                    before_record_ids = self._schedule_a_record_ids(active_review)
                    try:
                        job = await self.local_agent_service.enqueue_bring_forward(
                            filing,
                            active_review,
                            run_id=run_id,
                            before_record_ids=before_record_ids,
                        )
                        job_workspace_id = getattr(job, "workspace_id", None)
                        job_account = getattr(job, "expected_account", None)
                        job_device_id = getattr(job, "assigned_device_id", None)
                        status_scope = {}
                        if job_workspace_id:
                            status_scope["workspace_ids"] = {job_workspace_id}
                        elif job_account:
                            status_scope["expected_account"] = job_account
                        if job_device_id:
                            status_scope["device_id"] = job_device_id
                        agent_status = await self.local_agent_service.status(**status_scope)
                    except Exception as exc:
                        return await self._stop_safely(
                            filing_id,
                            run_id=run_id,
                            reason=f"The local FT Williams agent job could not be created: {exc}",
                            next_action="MANUAL_BRING_FORWARD",
                            audit_event="FTW_LOCAL_AGENT_JOB_FAILED",
                        )
                    job_status = getattr(job, "status", FTWLocalAgentJobStatus.QUEUED)
                    if job_status == FTWLocalAgentJobStatus.VERIFIED or getattr(job, "result_state", None) == "NO_LONGER_REQUIRED":
                        return await self._stop_safely(
                            filing_id,
                            run_id=run_id,
                            reason="Bring Forward was already completed. Refresh FT Williams data to continue.",
                            next_action="RETRY_AFTER_CURRENT_QUERY",
                            audit_event="FTW_LOCAL_AGENT_ALREADY_COMPLETED",
                        )
                    if job_status == FTWLocalAgentJobStatus.SUBMITTED:
                        reason = "Bring Forward was submitted. Waiting for FT Williams to confirm the current-year record."
                        can_advance = True
                    elif job_status == FTWLocalAgentJobStatus.CLAIMED:
                        reason = "The assigned FT Williams agent claimed the Bring Forward job."
                        can_advance = True
                    elif agent_status.connected:
                        reason = "Bring Forward is queued and waiting for the assigned FT Williams agent to start it."
                        can_advance = True
                    elif agent_status.pause_requested:
                        reason = "The assigned FT Williams agent is paused. Resume it to process Bring Forward."
                        can_advance = False
                    else:
                        reason = "Start or sign in to the assigned FT Williams agent; manual Bring Forward remains available."
                        can_advance = False
                    waiting = FTWAutomationDecision(
                        status=FTWAutomationStatus.PROCESSING if can_advance else FTWAutomationStatus.ACTION_NEEDED,
                        eligible=can_advance,
                        reasons=[reason],
                        next_action="WAIT_FOR_LOCAL_AGENT" if can_advance else "START_LOCAL_AGENT",
                        policy_version=self.settings.ftw_automation_policy_version,
                    )
                    await self._persist_decision(filing_id, waiting, run_id=run_id)
                    await self.repo.add_audit(
                        AuditLog(
                            filing_id=filing_id,
                            event="FTW_LOCAL_AGENT_JOB_QUEUED",
                            message="Bring Forward was queued for the paired client-local FT Williams agent.",
                            details={
                                "job_id": job.id,
                                "run_id": run_id,
                                "agent_connected": agent_status.connected,
                                "before_record_ids": before_record_ids,
                            },
                        )
                    )
                    return waiting
                if self.bring_forward_agent is None:
                    unavailable = FTWAutomationDecision(
                        status=FTWAutomationStatus.ACTION_NEEDED,
                        eligible=False,
                        reasons=["Automatic Bring Forward is enabled but no browser worker is available."],
                        next_action="LOGIN_TO_FTW",
                        policy_version=self.settings.ftw_automation_policy_version,
                    )
                    await self._persist_decision(filing_id, unavailable, run_id=run_id)
                    return unavailable
                await self._persist_decision(
                    filing_id,
                    FTWAutomationDecision(
                        status=FTWAutomationStatus.PROCESSING,
                        eligible=True,
                        reasons=["FT Williams Bring Forward is running for the configured demo plan."],
                        next_action="VERIFY_BRING_FORWARD",
                        policy_version=self.settings.ftw_automation_policy_version,
                    ),
                    run_id=run_id,
                )
                before_record_ids = self._schedule_a_record_ids(active_review)
                try:
                    result = await self.bring_forward_agent.bring_forward(filing_id, active_review)
                except Exception as exc:
                    return await self._stop_safely(
                        filing_id,
                        run_id=run_id,
                        reason=f"FT Williams Bring Forward stopped unexpectedly: {exc}",
                        next_action="RETRY",
                        audit_event="FTW_AUTOMATION_BRING_FORWARD_FAILED",
                    )
                await self.repo.add_audit(
                    AuditLog(
                        filing_id=filing_id,
                        event="FTW_AUTOMATION_BRING_FORWARD_COMPLETED" if result.success else "FTW_AUTOMATION_BRING_FORWARD_FAILED",
                        message=result.message,
                        details={
                            "run_id": run_id,
                            "state": result.state,
                            "audit_path": result.audit_path,
                            "before_record_ids": before_record_ids,
                        },
                    )
                )
                if not result.success:
                    failed_status = (
                        FTWAutomationStatus.ACTION_NEEDED
                        if result.state.upper() == "LOGIN_REQUIRED"
                        else FTWAutomationStatus.FAILED
                    )
                    failed = FTWAutomationDecision(
                        status=failed_status,
                        eligible=False,
                        reasons=[result.message],
                        next_action="LOGIN_TO_FTW" if failed_status == FTWAutomationStatus.ACTION_NEEDED else "RETRY",
                        policy_version=self.settings.ftw_automation_policy_version,
                    )
                    await self._persist_decision(filing_id, failed, run_id=run_id)
                    return failed
                await self.repo.update_filing(
                    filing_id,
                    {
                        "automation_bring_forward_target_key": self.policy.bring_forward_target_key(active_review),
                        "automation_bring_forward_submitted_at": datetime.utcnow(),
                        "automation_bring_forward_verified_at": None,
                        "automation_bring_forward_before_record_ids": before_record_ids,
                        "automation_bring_forward_new_record_ids": [],
                    },
                )
                try:
                    active_review = await self.review_service.prepare_review(
                        filing_id,
                        send_queries=True,
                        reuse_current_snapshot=False,
                    )
                except Exception as exc:
                    return await self._stop_safely(
                        filing_id,
                        run_id=run_id,
                        reason=f"Bring Forward was submitted, but the ftwLink re-query failed: {exc}",
                        next_action="RETRY_AFTER_CURRENT_QUERY",
                        audit_event="FTW_AUTOMATION_POST_BRING_FORWARD_QUERY_FAILED",
                    )
                await self.repo.upsert_ftwilliams_review(active_review)
                filing = await self.repo.get_filing(filing_id) or filing
                fields = await self.repo.list_fields(filing_id)
                active_review = await self._auto_select_new_schedule_a(
                    filing_id,
                    active_review,
                    fields,
                )
                after_record_ids = self._schedule_a_record_ids(active_review)
                new_record_ids = sorted(set(after_record_ids) - set(before_record_ids))
                if active_review.current_year_exists and not active_review.bring_forward_required:
                    await self.repo.update_filing(
                        filing_id,
                        {
                            "automation_bring_forward_verified_at": datetime.utcnow(),
                            "automation_bring_forward_new_record_ids": new_record_ids,
                        },
                    )
                    filing = await self.repo.get_filing(filing_id) or filing
                decision = self.policy.evaluate(filing, active_review, fields)
                await self._persist_decision(filing_id, decision, run_id=run_id)
                await self.repo.add_audit(
                    AuditLog(
                        filing_id=filing_id,
                        event="FTW_AUTOMATION_POST_BRING_FORWARD_QUERY",
                        message="FT Williams current data was queried again after Bring Forward.",
                        details={
                            "run_id": run_id,
                            "status": decision.status.value,
                            "reasons": decision.reasons,
                            "before_record_ids": before_record_ids,
                            "after_record_ids": after_record_ids,
                            "new_record_ids": new_record_ids,
                        },
                    )
                )

            if (
                decision.status != FTWAutomationStatus.SAFE_TO_SEND
                or not self.settings.ftw_automation_auto_send_enabled
            ):
                return decision

            processing = FTWAutomationDecision(
                status=FTWAutomationStatus.PROCESSING,
                eligible=True,
                reasons=["Eligible updates are being sent through the guarded FT Williams workflow."],
                next_action="VERIFY_FTW_UPDATE",
                policy_version=self.settings.ftw_automation_policy_version,
            )
            await self._persist_decision(filing_id, processing, run_id=run_id)
            await self.repo.add_audit(
                AuditLog(
                    filing_id=filing_id,
                    event="FTW_AUTOMATION_SEND_STARTED",
                    message="Safe demo-plan filing entered the existing guarded FT Williams send workflow.",
                    details={"run_id": run_id, "policy_version": decision.policy_version},
                )
            )
            try:
                selected_ids, include_brokers = automatic_selection(active_review)
                updated_review = await self.review_service.approve_and_update(
                    filing_id,
                    reason=f"Automated demo-plan update ({decision.policy_version})",
                    send_to_ftw=True,
                    refresh_current_before_update=True,
                    run_edit_checks=True,
                    override_blockers=False,
                    selected_field_ids=selected_ids,
                    include_broker_updates=include_brokers,
                )
                if updated_review is None:
                    raise ValueError("FT Williams did not return an update result.")
                updated_review.decision_policy_version = POLICY_VERSION
                partial = bool(updated_review.update_verification_success and (unresolved_ordinary_fields(updated_review)
                    or updated_review.broker_updates_pending
                    or schedule_prerequisites(updated_review)
                    or (updated_review.plan_year_conflict and not updated_review.plan_year_resolution)
                    or any(f.decision == FTWFieldDecision.WILL_UPDATE and f.changed for f in updated_review.fields)))
                updated_review.update_progress = 'PARTIAL' if partial else ('COMPLETE' if updated_review.update_verification_success else 'PENDING')
                await self.repo.upsert_ftwilliams_review(updated_review)
                refreshed_filing = await self.repo.get_filing(filing_id) or filing
                completed = self.policy.evaluate(refreshed_filing, updated_review, fields)
                if completed.status != FTWAutomationStatus.COMPLETED and not partial:
                    completed = FTWAutomationDecision(
                        status=FTWAutomationStatus.FAILED,
                        eligible=False,
                        reasons=[updated_review.error_message or "FT Williams read-back verification did not complete."],
                        next_action="RETRY_AFTER_CURRENT_QUERY",
                        policy_version=self.settings.ftw_automation_policy_version,
                    )
                await self._persist_decision(filing_id, completed, run_id=run_id)
                await self.repo.add_audit(
                    AuditLog(
                        filing_id=filing_id,
                        event=(
                            "FTW_AUTOMATION_PARTIAL" if partial else "FTW_AUTOMATION_COMPLETED"
                            if completed.status == FTWAutomationStatus.COMPLETED
                            else "FTW_AUTOMATION_FAILED"
                        ),
                        message=(
                            "Independent updates were verified; unresolved fields remain unchanged." if partial else "Automated FT Williams update was verified by read-back."
                            if completed.status == FTWAutomationStatus.COMPLETED
                            else "Automated FT Williams update did not pass read-back verification."
                        ),
                        details={"run_id": run_id, "reasons": completed.reasons},
                    )
                )
                return completed
            except Exception as exc:
                failed = FTWAutomationDecision(
                    status=FTWAutomationStatus.FAILED,
                    eligible=False,
                    reasons=[str(exc)],
                    next_action="RETRY_AFTER_CURRENT_QUERY",
                    policy_version=self.settings.ftw_automation_policy_version,
                )
                await self._persist_decision(filing_id, failed, run_id=run_id)
                await self.repo.add_audit(
                    AuditLog(
                        filing_id=filing_id,
                        event="FTW_AUTOMATION_FAILED",
                        message="Automated FT Williams processing stopped safely.",
                        details={"run_id": run_id, "error": str(exc)},
                    )
                )
                return failed

    async def _auto_select_new_schedule_a(
        self,
        filing_id: str,
        review: FTWilliamsReview | None,
        fields: list[ExtractedField],
    ) -> FTWilliamsReview | None:
        if (
            not review
            or self.policy._test_target_error(review)
            or review.schedule_a_match
            or review.bring_forward_required
            or not review.current_year_exists
            or not review.schedule_a_candidates
            or not review.schedule_a_records
        ):
            return review
        candidate_sequences = {
            str(candidate.get("ftw_seq_no") or "").strip()
            for candidate in review.schedule_a_candidates
            if str(candidate.get("ftw_seq_no") or "").strip()
        }
        record_sequences = {
            str(record.get("ftw_seq_no") or "").strip()
            for record in review.schedule_a_records
            if str(record.get("ftw_seq_no") or "").strip() and record.get("query_results")
        }
        if not candidate_sequences or not candidate_sequences.issubset(record_sequences):
            return review

        threshold = min(1.0, max(0.0, self.settings.ftw_automation_confidence_threshold))
        carrier_field = self._trusted_identity_field(fields, "InsCarrierName", threshold)
        if carrier_field is None:
            return review
        contract_field = self._trusted_identity_field(fields, "InsContractNum", threshold)
        if contract_field is None:
            return review
        strong_candidates = [
            candidate
            for candidate in review.schedule_a_candidates
            if int(candidate.get("strong_matches") or 0) > 0
        ]
        if strong_candidates:
            if contract_field is None:
                return review
            extracted_contract = self._normalize_contract(
                contract_field.proposed_value or contract_field.value
            )
            records_by_sequence = {
                str(record.get("ftw_seq_no") or "").strip(): record
                for record in review.schedule_a_records
                if str(record.get("ftw_seq_no") or "").strip()
            }
            for candidate in strong_candidates:
                sequence = str(candidate.get("ftw_seq_no") or "").strip()
                record = records_by_sequence.get(sequence) or {}
                current = record.get("query_results") or {}
                current_contract = self._normalize_contract(
                    current.get("InsContractNum")
                    or current.get("INS_CONTRACT_NUM")
                    or candidate.get("contract")
                )
                # Shared carrier EIN/NAIC identifies the insurer, not the
                # insurance contract. Only prepare a new Schedule A when every
                # otherwise-strong candidate has a known, different contract.
                if not current_contract or current_contract == extracted_contract:
                    return review
        carrier = str(carrier_field.proposed_value or carrier_field.value).strip()
        contract = str(
            (contract_field.proposed_value or contract_field.value) if contract_field else ""
        ).strip()
        carrier_ein_field = self._trusted_identity_field(fields, "InsCarrierEIN", threshold)
        if FTWilliamsReviewService._possible_padded_contract_matches({
            'contract': contract, 'carrier_ein': (carrier_ein_field.proposed_value or carrier_ein_field.value) if carrier_ein_field else None,
        }, review.schedule_a_records):
            return review
        selected = await self.review_service.select_schedule_a_match(
            filing_id,
            FTWilliamsScheduleAMatchRequest(
                create_new=True,
                carrier=carrier,
                carrier_ein=(
                    str(carrier_ein_field.proposed_value or carrier_ein_field.value).strip()
                    if carrier_ein_field
                    else None
                ),
                contract=contract or None,
                schedule_desc=carrier,
            ),
        )
        await self.repo.upsert_ftwilliams_review(selected)
        await self.repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event="FTW_AUTOMATION_SCHEDULE_A_ADD_NEW_SELECTED",
                message="Automation prepared a new Schedule A because no existing record matched the trusted contract identity.",
                details={
                    "candidate_count": len(review.schedule_a_candidates),
                    "carrier": carrier,
                    "contract": contract or None,
                    "policy_version": self.settings.ftw_automation_policy_version,
                },
            )
        )
        return selected

    @staticmethod
    def _trusted_identity_field(
        fields: list[ExtractedField],
        tag: str,
        threshold: float,
    ) -> ExtractedField | None:
        for field in fields:
            if resolve_ftw_tag(field) != tag:
                continue
            if not str(field.proposed_value or field.value or "").strip():
                continue
            if field.status == ExtractedFieldStatus.EDITED:
                return field
            deterministic_layout_source = (
                field.source_text in {
                    "Anthem combined Schedule A report",
                    "AFLAC Schedule A earnings report",
                    "Colonial Life / Paul Revere Schedule A statement",
                }
                and field.page is not None
            )
            if (
                deterministic_layout_source
                or (
                    field.confidence >= threshold
                    and field.status not in {
                        ExtractedFieldStatus.MISSING,
                        ExtractedFieldStatus.LOW_CONFIDENCE,
                        ExtractedFieldStatus.UNMAPPED,
                    }
                    and (str(field.source_text or "").strip() or field.page is not None)
                )
            ):
                return field
        return None

    @staticmethod
    def _normalize_contract(value: object) -> str:
        text = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
        if not text:
            return ""
        return re.sub(r"\d+", lambda match: match.group(0).lstrip("0") or "0", text)

    @staticmethod
    def _schedule_a_record_ids(review: FTWilliamsReview | None) -> list[str]:
        if not review:
            return []
        values: set[str] = set()
        for record in review.schedule_a_records or []:
            value = str(
                record.get("ftw_seq_no")
                or record.get("FTWSeqNo")
                or record.get("SeqNo")
                or ""
            ).strip()
            if value:
                values.add(value)
        return sorted(values)

    async def _persist_decision(
        self,
        filing_id: str,
        decision: FTWAutomationDecision,
        *,
        run_id: str,
    ) -> None:
        values = {
            "automation_status": decision.status,
            "automation_reasons": list(decision.reasons),
            "automation_next_action": decision.next_action,
            "automation_policy_version": decision.policy_version,
            "automation_last_evaluated_at": decision.evaluated_at,
            "automation_run_id": run_id,
            "automation_completed_at": None,
        }
        if decision.status == FTWAutomationStatus.COMPLETED:
            values["automation_completed_at"] = datetime.utcnow()
            review = await self.repo.get_ftwilliams_review(filing_id)
            if review:
                outcome = FTWilliamsReviewService.verified_outcome_summary(review)
                if (outcome["verified_update_count"] is None and review.update_attempted_count == 0
                        and review.current_query_success and review.current_query_complete is True):
                    outcome = {"verified_update_count": 0, "verified_update_at": datetime.utcnow(),
                               "verified_update_action": "NO_CHANGE", "verified_receipt_id": None}
                values.update(outcome)
        await self.repo.update_filing(filing_id, values)
        filing=await self.repo.get_filing(filing_id)
        if filing and filing.schedule_a_parent_filing_id:
            from app.services.schedule_a_group_workflow import sync_group_overview
            await sync_group_overview(self.repo,filing.schedule_a_parent_filing_id)

    async def _stop_safely(
        self,
        filing_id: str,
        *,
        run_id: str,
        reason: str,
        next_action: str,
        audit_event: str,
    ) -> FTWAutomationDecision:
        decision = FTWAutomationDecision(
            status=FTWAutomationStatus.FAILED,
            eligible=False,
            reasons=[reason],
            next_action=next_action,
            policy_version=self.settings.ftw_automation_policy_version,
        )
        await self._persist_decision(filing_id, decision, run_id=run_id)
        await self.repo.add_audit(
            AuditLog(
                filing_id=filing_id,
                event=audit_event,
                message="Automated FT Williams processing stopped safely.",
                details={"run_id": run_id, "error": reason},
            )
        )
        return decision
