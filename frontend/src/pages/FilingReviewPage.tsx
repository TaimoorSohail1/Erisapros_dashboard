import {
  AlertTriangle,
  Ban,
  Check,
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  Edit3,
  Eye,
  ExternalLink,
  FileText,
  ListChecks,
  Lock,
  Plus,
  RefreshCw,
  Search,
  SearchX,
  ShieldCheck,
  Sparkles,
  SlidersHorizontal,
  X,
  XCircle,
} from "lucide-react";
import type { FormEvent, ReactNode } from "react";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "../router";
import { ftwWorkflowStep } from "../ftwWorkflowStep";
import { sentExtractionWarnings } from "../sentExtractionWarnings";
import { AttachmentCountNotice } from "../ui/AttachmentCountNotice";
import { FilingProcessingNotice } from "../ui/FilingProcessingNotice";
import { brokerMatchChoices, brokerCurrentRows, type BrokerMatchChoice } from "../brokerMatchChoices";
import { useDialogFocus } from "../ui/useDialogFocus";
import {
  ApiRequestError,
  FieldDecisionUnconfirmedError,
  FTWSendUnconfirmedError,
  confirmFTWilliamsBringForward,
  getFiling,
  getFieldDecision,
  getFTWSendOperation,
  getFTWLocalAgentStatus,
  getFTWilliamsBringForwardLink,
  reconcileFTWilliamsBringForward,
  openFTWilliamsAuditPDF,
  prepareFTWilliamsReview,
  regenerateXml,
  reEvaluateFilingRules,
  rejectFiling,
  resolveFTWilliamsPlanYearConflict,
  retryExtraction,
  saveManualFTWilliamsMatch,
  selectFTWilliamsScheduleAMatch,
  setFTWilliamsScheduleABrokerMatches,
  sendApprovedFTWilliamsUpdate,
  updateField,
  updateFTWilliamsScheduleABrokerRows,
  loadFTWilliamsBrokerReviewContext,
  saveFTWilliamsBrokerIdentityReview,
} from "../api";
import type { BrokerIdentityReviewRequest, BrokerRosterReviewRequest, ClientFacingError, ClientRejectedField, ExtractedField, FilingDetail, FTWLocalAgentStatus, FTWilliamsComparisonField, FTWilliamsReview, FTWilliamsUpdateReceipt, ScheduleABrokerMatch, ScheduleABrokerRow, ScheduleABrokerRosterReview, ScheduleAContractType, ScheduleAWorksheetSummary } from "../types";
import { BrokerRosterPanel } from "../ui/BrokerRosterPanel";
import { InlineLoader, Skeleton } from "../ui/Loading";
import { FTWilliamsDiagnostic } from "../ui/FTWilliamsDiagnostic";
import { refreshFTWilliamsFailures } from "../ui/ftWilliamsNotificationStore";
import { formatDate, formatFilingDisplayName, percent } from "../utils";

type ReviewTab = "NEEDS_DECISION" | "WILL_UPDATE" | "SAME" | "MISSING" | "LOW_CONFIDENCE" | "ALL";
type WorkflowStepKey = "INTAKE" | "EXTRACTION" | "FTW_LOADED" | "REVIEW" | "FTW_UPDATE";
type FilterValue = "ALL" | string;
type ContractTypeFilter = "ALL" | ScheduleAContractType;

type ReviewRowGroup = "NEEDS_DECISION" | "WILL_UPDATE" | "SAME" | "MISSING" | "LOW_CONFIDENCE" | "TECHNICAL";
type ReviewToast = {
  code?: string | null;
  message: string;
  nextAction?: string | null;
  reason?: string | null;
  sticky?: boolean;
  title: string;
  tone: "error" | "success" | "warning" | "info";
} | null;

type TimedOutFtwRequest = { filingId: string; previousReceiptId: string | null };
type SendValidationNotice = {
  fieldId?: string | null;
  fieldLabel?: string;
  issueCount: number;
  message: string;
} | null;
type FieldSaveOptions = {
  decision?: "SET_VALUE" | "KEEP_CURRENT";
  markMissing?: boolean;
  successMessage?: string;
  successTitle?: string;
};
const REVIEW_POLL_MS = 30000;
const LOCAL_AGENT_POLL_MS = 5000;
const EXPERIENCE_SCHEDULE_A_RULES = new Set([
  "schedule_a_part_iii_9a_premiums_1_amount_received",
  "schedule_a_part_iii_9a_2_increase_decrease_in_amount_due_but_unpaid",
  "schedule_a_part_iii_9a_3_increase_decrease_in_unearned_premium_reserve",
  "schedule_a_part_iii_9a_4_earned_1_2_3",
  "schedule_a_part_iii_9b_1_benefit_charges_1_claims_paid",
  "schedule_a_part_iii_9b_2_increase_decrease_in_claim_reserves",
  "schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2",
  "schedule_a_part_iii_9b_4_claims_charged",
  "schedule_a_part_iii_9c_1_a_commissions",
  "schedule_a_part_iii_9c_1_b_administrative_service_or_other_fees",
  "schedule_a_part_iii_9c_1_c_other_specific_acquisition_costs",
  "schedule_a_part_iii_9c_1_d_other_expenses",
  "schedule_a_part_iii_9c_1_e_taxes",
  "schedule_a_part_iii_9c_1_f_charges_for_risks_or_other_contingencies",
  "schedule_a_part_iii_9c_1_g_other_retention_charges",
  "schedule_a_part_iii_9c_1_h_total_retention",
  "schedule_a_part_iii_9c_2_dividends_or_retroactive_rate_refunds",
  "schedule_a_part_iii_9d_1_status_of_policyholder_reserves_at_end_of_year_1_amount_held_to_provide_benefits_after_retirement",
  "schedule_a_part_iii_9d_2_claim_reserves",
  "schedule_a_part_iii_9d_3_other_reserves",
  "schedule_a_part_iii_9e_dividends_or_retroactive_rate_refunds_due",
]);
const NONEXPERIENCE_SCHEDULE_A_RULES = new Set([
  "schedule_a_part_iii_10a_total_premiums_or_subscription_charges_paid_to_carrier",
]);
const NONEXPERIENCE_DERIVED_ZERO_RULES = new Set([
  "schedule_a_part_iii_9a_4_earned_1_2_3",
  "schedule_a_part_iii_9b_3_incurred_claims_add_1_and_2",
  "schedule_a_part_iii_9c_1_h_total_retention",
]);
const STRUCTURED_BROKER_SUMMARY_RULES = new Set([
  "schedule_a_part_i_3a_name_of_agent_broker_person",
  "schedule_a_part_i_3b_amount_of_commissions",
  "schedule_a_part_i_3c_amount_of_fees",
  "schedule_a_part_i_3d_purpose",
  "schedule_a_part_i_3e_organizational_code",
]);
const RETIRED_REVIEW_RULE_KEYS = new Set([
  "form_5500_part_i_2a_plan_administrator_name",
  "form_5500_part_ii_6_plan_is_a_welfare_plan",
  "form_5500_part_ii_9_plan_funding_arrangement",
  "form_5500_part_ii_10a_plan_benefit_arrangement",
  "form_5500_part_ii_10b_schedules_attached",
]);
const FTW_ORGANIZATION_CODE_OPTIONS = [
  { value: "0", label: "Other" },
  { value: "1", label: "Banking or financial institution" },
  { value: "2", label: "Trust company" },
  { value: "3", label: "Insurance agent or broker" },
  { value: "4", label: "Non-insurance agent or broker" },
  { value: "5", label: "Third-party administrator" },
  { value: "6", label: "Investment company or mutual fund" },
  { value: "7", label: "Investment manager or adviser" },
  { value: "8", label: "Labor union" },
  { value: "9", label: "Foreign entity" },
] as const;

interface ReviewDecisionRow {
  key: string;
  fieldId?: string | null;
  label: string;
  formLabel: string;
  section: string;
  sourceLabel: string;
  currentFtw: string;
  extracted: string;
  proposed: string;
  shortenedProposal?: string;
  issue: string;
  statusLabel: string;
  group: ReviewRowGroup;
  priority: ExtractedField["priority"];
  confidence: number;
  extractedField?: ExtractedField;
  failedByFtw?: boolean;
  ftwFailureReason?: string;
  validationStatus?: string;
  validationBlocking?: boolean;
  staged?: boolean;
  validationExpectedFormat?: string;
  decision?: FTWilliamsComparisonField["decision"];
}

interface ScheduleAIdentitySummary {
  carrier: string;
  carrierEin: string;
  contract: string;
  sequence: string;
}

export function FilingReviewPage() {
  const { id } = useParams();
  const [filing, setFiling] = useState<FilingDetail | null>(null);
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState("");
  const [activeTab, setActiveTab] = useState<ReviewTab>("NEEDS_DECISION");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<FilterValue>("ALL");
  const [priorityFilter, setPriorityFilter] = useState<FilterValue>("ALL");
  const [sectionFilter, setSectionFilter] = useState<FilterValue>("ALL");
  const [formFilter, setFormFilter] = useState<FilterValue>("ALL");
  const [contractTypeFilter, setContractTypeFilter] = useState<ContractTypeFilter>("ALL");
  const [reviewPage, setReviewPage] = useState(1);
  const [selectedFieldId, setSelectedFieldId] = useState<string | null>(null);
  const [pollVersion, setPollVersion] = useState(0);
  const retryInFlightRef = useRef(false);
  const [ftwBusy, setFtwBusy] = useState(false);
  const [ftwSendBusy, setFtwSendBusy] = useState(false);
  const [timedOutFtwRequest, setTimedOutFtwRequest] = useState<TimedOutFtwRequest | null>(null);
  const [auditPdfBusy, setAuditPdfBusy] = useState(false);
  const [xmlBusy, setXmlBusy] = useState(false);
  const [retryBusy, setRetryBusy] = useState(false);
  const [decisionAction, setDecisionAction] = useState<"reject" | null>(null);
  const [fieldSavingIds, setFieldSavingIds] = useState<Set<string>>(new Set());
  const [fieldOperations, setFieldOperations] = useState<Record<string, string>>({});
  const fieldSaveRequests = useRef(new Set<string>());
  const [fieldValidationErrors, setFieldValidationErrors] = useState<Record<string, string>>({});
  const [rulesBusy, setRulesBusy] = useState(false);
  const [toast, setToast] = useState<ReviewToast>(null);
  const [sendValidationNotice, setSendValidationNotice] = useState<SendValidationNotice>(null);
  const [activeWorkflowStep, setActiveWorkflowStep] = useState<WorkflowStepKey | null>(null);
  const [showTechnicalDrawer, setShowTechnicalDrawer] = useState(false);
  const [showReviewStatus, setShowReviewStatus] = useState(false);
  const [showExcludedFields, setShowExcludedFields] = useState(false);
  const [showFtwSendConfirm, setShowFtwSendConfirm] = useState(false);
  const [selectedSendFieldIds, setSelectedSendFieldIds] = useState<string[]>([]);
  const [includeSendBrokerUpdates, setIncludeSendBrokerUpdates] = useState(false);
  const [showBringForwardConfirm, setShowBringForwardConfirm] = useState(false);
  const [showAdvancedReview, setShowAdvancedReview] = useState(false);
  const [localAgentStatus, setLocalAgentStatus] = useState<FTWLocalAgentStatus | null>(null);
  const previousFilingRef = useRef<FilingDetail | null>(null);
  const bringForwardOpenedRef = useRef(false);
  const ftwSendInFlightRef = useRef(false);
  const ftwSendRequestRef = useRef<{ signature: string; id: string } | null>(null);
  const auditPdfInFlightRef = useRef(false);
  const pendingFtwSend = Boolean(filing?.ftw_send_operation_id &&
    ["QUEUED", "RUNNING", "VERIFYING", "UNKNOWN"].includes(filing.ftw_send_operation_state || ""));
  const pollingPaused = ftwBusy || ftwSendBusy || auditPdfBusy || xmlBusy || retryBusy || rulesBusy || Boolean(decisionAction) || fieldSavingIds.size > 0;
  const shouldPollReview = !pollingPaused && (
    isProcessingStatus(filing?.status ?? "UPLOADED")
    || Boolean(filing?.import_reprocessing_job_id)
    || ["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing?.processing_summary?.extraction_status || "")
    || ["PROCESSING", "BRING_FORWARD_REQUIRED", "SAFE_TO_SEND"].includes(filing?.automation_status || "DISABLED")
    || Boolean(timedOutFtwRequest?.filingId === id)
    || pendingFtwSend
  );

  useEffect(() => {
    const operationId = filing?.ftw_send_operation_id;
    if (!id || !operationId || !pendingFtwSend) return;
    let active = true;
    let inFlight = false;
    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const result = await getFTWSendOperation(id, operationId);
        if (!active) return;
        if (["SUCCEEDED", "FAILED", "STALE"].includes(result.state)) {
          ftwSendRequestRef.current = null;
          const updated = await getFiling(id);
          if (!active) return;
          setFiling(updated); previousFilingRef.current = updated;
          setToast(result.state === "SUCCEEDED"
            ? { tone: "success", title: "FT Williams update verified", message: "The selected changes were checked against saved FT Williams values.", sticky: true }
            : { tone: "error", title: result.state === "STALE" ? "Queued update needs refreshing" : "FT Williams needs attention",
                message: result.error || "Refresh the filing to see the remaining issue.", sticky: true });
        } else {
          setFiling(current => current && current.id === id
            ? { ...current, ftw_send_operation_state: result.state } : current);
          setToast({ tone: "info", title: result.state === "QUEUED" ? "Update queued" : "Update in progress",
            message: result.state === "QUEUED" ? "This update will continue automatically when the current plan update finishes."
              : "We’re checking the saved FT Williams result. No additional send is needed." });
        }
      } catch {
        // Observation failure never authorizes a second submission. Keep the
        // durable operation ID and resume polling after the connection recovers.
      } finally { inFlight = false; }
    };
    void poll(); const timer = window.setInterval(() => void poll(), 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [id, filing?.ftw_send_operation_id, pendingFtwSend]);

  useEffect(() => setShowAdvancedReview(false), [id]);

  useEffect(() => setTimedOutFtwRequest(null), [id]);
  useEffect(() => {
    if (!timedOutFtwRequest) return;
    // Observe the saved result only. A gateway timeout never authorizes a retry.
    const timer = window.setTimeout(() => setTimedOutFtwRequest(null), 10 * 60_000);
    return () => window.clearTimeout(timer);
  }, [timedOutFtwRequest]);
  useEffect(() => {
    const recovered = timedOutFtwResultToast(filing, timedOutFtwRequest);
    if (!recovered) return;
    setToast(recovered);
    setTimedOutFtwRequest(null);
  }, [filing, timedOutFtwRequest]);

  useEffect(() => {
    if (!filing?.automation_status || filing.automation_status === "DISABLED") return;
    let active = true;
    async function loadLocalAgentStatus() {
      try {
        const result = await getFTWLocalAgentStatus();
        if (active) setLocalAgentStatus(result);
      } catch {
        if (active) setLocalAgentStatus(null);
      }
    }
    loadLocalAgentStatus();
    const interval = window.setInterval(loadLocalAgentStatus, LOCAL_AGENT_POLL_MS);
    return () => {
      active = false;
      window.clearInterval(interval);
    };
  }, [filing?.automation_status]);

  useEffect(() => {
    if (!id) return;
    if (pollingPaused) return;
    const filingId = id;
    let active = true;
    let requestInFlight = false;

    async function load({ announceChanges = false }: { announceChanges?: boolean } = {}) {
      if (requestInFlight) return;
      requestInFlight = true;
      try {
        const result = await getFiling(filingId);
        if (!active) return;
        const toastMessage = announceChanges ? reviewChangeToast(previousFilingRef.current, result) : null;
        previousFilingRef.current = result;
        setFiling(result);
        if (toastMessage) setToast(toastMessage);
      } catch (error) {
        if (active) setMessage(error instanceof Error ? error.message : "Could not load filing");
      } finally {
        requestInFlight = false;
      }
    }

    load();
    const interval = shouldPollReview
      ? window.setInterval(() => load({ announceChanges: true }), REVIEW_POLL_MS)
      : undefined;
    return () => {
      active = false;
      if (interval) window.clearInterval(interval);
    };
  }, [id, pollVersion, pollingPaused, shouldPollReview]);

  // Another browser session can update this filing. Refresh the persisted
  // snapshot on focus without sending another request to FT Williams.
  useEffect(() => {
    if (!id) return;
    const filingId = id;
    let active = true;
    let requestInFlight = false;

    async function refreshFilingSnapshot() {
      if (document.visibilityState !== "visible") return;
      if (pollingPaused || bringForwardOpenedRef.current || requestInFlight) return;
      requestInFlight = true;
      try {
        const updated = await getFiling(filingId);
        if (!active) return;
        previousFilingRef.current = updated;
        setFiling(updated);
      } catch {
        // Keep the last valid snapshot. A passive refresh must never clear it.
      } finally {
        requestInFlight = false;
      }
    }

    function handleVisibilityChange() {
      if (document.visibilityState === "visible") void refreshFilingSnapshot();
    }

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("focus", refreshFilingSnapshot);
    return () => {
      active = false;
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("focus", refreshFilingSnapshot);
    };
  }, [id, pollingPaused]);

  const fields = (filing?.fields ?? []).filter((field) => !isRetiredReviewField(field));
  const ftwReview = filing?.ftw_review || null;
  const ftwPlanUrl = ftwPlanPageUrl(ftwReview);
  const scheduleAContractType = ftwReview?.schedule_a_contract_type || filing?.schedule_a_contract_type || "UNKNOWN";
  const scheduleABrokerRows = ftwReview?.schedule_a_broker_rows ?? filing?.schedule_a_broker_rows ?? [];
  const brokerRoster = ftwReview?.schedule_a_broker_roster ?? filing?.schedule_a_broker_roster;
  const scheduleABrokerMatches = ftwReview?.schedule_a_broker_matches || [];
  const planYearConflictRequired = Boolean(
    ftwReview?.plan_year_conflict
    && !ftwReview?.plan_year_resolution,
  );
  const scheduleAWorksheetSummaries = ftwReview?.schedule_a_worksheet_summaries?.length ? ftwReview.schedule_a_worksheet_summaries : filing?.schedule_a_worksheet_summaries || [];
  const reviewRelevantFields = fields.filter((field) => fieldAllowedForContractType(field, scheduleAContractType));
  const excludedFields = fields.filter((field) => !fieldAllowedForContractType(field, scheduleAContractType));
  const missingHigh = reviewRelevantFields.filter((field) => field.priority === "HIGH" && field.status === "MISSING");
  const missingOther = reviewRelevantFields.filter((field) => field.status === "MISSING" && field.priority !== "HIGH");
  const lowConfidence = reviewRelevantFields.filter((field) => field.status === "LOW_CONFIDENCE");
  const unmapped = reviewRelevantFields.filter((field) => field.status === "UNMAPPED");
  const extracted = reviewRelevantFields.filter((field) => field.priority !== "IGNORE"
    && field.status !== "MISSING" && field.status !== "UNMAPPED" && hasValue(field));
  const matched = reviewRelevantFields.filter((field) => field.status === "MATCHED" || field.status === "EDITED");
  const actionFields = useMemo(
    () => [...missingHigh, ...lowConfidence, ...unmapped, ...missingOther].sort(compareFields),
    [missingHigh, lowConfidence, unmapped, missingOther],
  );
  const reviewRows = useMemo(
    () => buildReviewDecisionRows(fields, filing?.ftw_review || null, scheduleAContractType, false, Boolean(scheduleABrokerRows.length)),
    [fields, filing?.ftw_review, scheduleABrokerRows.length, scheduleAContractType],
  );
  const allReviewRows = useMemo(
    () => buildReviewDecisionRows(fields, filing?.ftw_review || null, scheduleAContractType, true, Boolean(scheduleABrokerRows.length)),
    [fields, filing?.ftw_review, scheduleABrokerRows.length, scheduleAContractType],
  );
  const visibleReviewRows = useMemo(
    () => showExcludedFields ? allReviewRows : reviewRows,
    [allReviewRows, reviewRows, showExcludedFields],
  );
  const sectionOptions = useMemo(() => [...new Set(visibleReviewRows.map((row) => row.section))].sort(), [visibleReviewRows]);
  const needsDecisionRows = reviewRows.filter(isDecisionTabRow);
  const willUpdateRows = reviewRows.filter((row) => row.group === "WILL_UPDATE");
  const sendableUpdateRows = willUpdateRows.filter((row) => !row.staged);
  const stagedRowCount = willUpdateRows.length - sendableUpdateRows.length;
  const sameRows = reviewRows.filter((row) => row.group === "SAME");
  const missingRows = reviewRows.filter((row) => row.group === "MISSING");
  const lowConfidenceRows = reviewRows.filter((row) => row.group === "LOW_CONFIDENCE");
  const actionRequiredRows = reviewRows.filter(isActionRequiredRow);
  const fieldValidationBlockerRows = reviewRows.filter((row) => row.validationBlocking);
  const brokerValidationIssues = scheduleABrokerRows.flatMap((row, index) =>
    brokerRowValidationIssues(row).map((message) => ({ index, message })),
  );
  const brokerActionRequiredIndexes = new Set([
    ...brokerValidationIssues.map((issue) => issue.index),
    ...(
      ftwReview?.current_query_success
      && ftwReview.current_year_exists
      && !ftwReview.bring_forward_required
        ? scheduleABrokerMatches.filter((match) => !match.resolved).map((match) => match.extracted_index)
        : []
    ),
  ]);
  const brokerActionRequiredCount = brokerRoster ? ((brokerRoster.mode === "REPLACE" || brokerRoster.write_strategy === "MERGE") && brokerRoster.destination_ready !== false ? 0 : 1) : brokerActionRequiredIndexes.size;
  const brokerUpdatesPending = hasPendingBrokerUpdate(ftwReview, brokerActionRequiredCount);
  const hardValidationBlockerCount = fieldValidationBlockerRows.length + (brokerRoster?.write_strategy === "MERGE" ? 0 : brokerValidationIssues.length);
  const representedYearConflict = ftwReview?.fields.some((field) => field.decision === "CONFLICT" && /(?:form_5500_part_i_[67]_plan_year|schedule_a_part_iv_4[de]_plan_year)/.test(field.rule_key || ""));
  const actionRequiredCount = actionRequiredRows.length + Number(planYearConflictRequired && !representedYearConflict);
  const actionRequiredLabels = [
    ...actionRequiredRows.map((row) => row.label),
    ...(brokerRoster && brokerActionRequiredCount ? [brokerRoster.destination_ready === false
      ? "Schedule A destination" : "Broker list verification"] : []),
    ...(!brokerRoster ? [...brokerActionRequiredIndexes] : []).map((index) => scheduleABrokerRows[index]?.name
      ? `Broker: ${scheduleABrokerRows[index].name}`
      : `Broker row ${index + 1}`),
    ...(planYearConflictRequired ? ["Plan year selection"] : []),
  ].filter((label, index, labels) => Boolean(label) && labels.indexOf(label) === index);
  const verifiedUpdateComplete = isVerifiedFTWilliamsUpdate(ftwReview);
  const verifiedNoChangeComplete = isVerifiedNoChange(filing);
  const displayRows = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return visibleReviewRows.filter((row) => {
      const haystack = [
        row.label,
        row.formLabel,
        row.sourceLabel,
        row.currentFtw,
        row.extracted,
        row.proposed,
        row.issue,
        row.statusLabel,
        row.section,
      ].join(" ").toLowerCase();
      return (
        (!needle || haystack.includes(needle)) &&
        (activeTab === "ALL" || (activeTab === "NEEDS_DECISION" ? isDecisionTabRow(row) : row.group === activeTab)) &&
        (statusFilter === "ALL" || row.group === statusFilter) &&
        (priorityFilter === "ALL" || row.priority === priorityFilter) &&
        (sectionFilter === "ALL" || row.section === sectionFilter) &&
        (formFilter === "ALL" || row.formLabel.toUpperCase().replace(" ", "_") === formFilter) &&
        (contractTypeFilter === "ALL" || scheduleAContractType === contractTypeFilter)
      );
    });
  }, [activeTab, contractTypeFilter, formFilter, priorityFilter, visibleReviewRows, scheduleAContractType, search, sectionFilter, statusFilter]);
  const reviewRowsPerPage = 8;
  const reviewTotalPages = Math.max(1, Math.ceil(displayRows.length / reviewRowsPerPage));
  const paginatedDisplayRows = displayRows.slice((reviewPage - 1) * reviewRowsPerPage, reviewPage * reviewRowsPerPage);

  useEffect(() => {
    setReviewPage(1);
  }, [activeTab, contractTypeFilter, formFilter, priorityFilter, search, sectionFilter, showExcludedFields, statusFilter]);

  useEffect(() => {
    setReviewPage((current) => Math.min(current, reviewTotalPages));
  }, [reviewTotalPages]);
  const selectedField = useMemo(
    () => selectedFieldId ? fields.find((field) => field.id === selectedFieldId) : undefined,
    [fields, selectedFieldId],
  );
  const selectedReviewRow = selectedFieldId
    ? reviewRows.find((row) => row.fieldId === selectedFieldId)
    : undefined;
  const expectsForm5500Current = expectsCurrentForForm(reviewRelevantFields, reviewRows, "FORM_5500");
  const expectsScheduleACurrent = expectsCurrentForForm(reviewRelevantFields, reviewRows, "SCHEDULE_A");
  const form5500CurrentLoaded = hasLoadedCurrentForForm(ftwReview, "FORM_5500");
  const scheduleACurrentLoaded = hasLoadedCurrentForForm(ftwReview, "SCHEDULE_A");
  const scheduleAIsNew = Boolean(ftwReview?.schedule_a_match?.create_new);
  const scheduleAMatchLabel = scheduleAIsNew ? "New prepared" : ftwReview?.schedule_a_match ? "Matched" : "Pending";
  const scheduleASafetyReady = !expectsScheduleACurrent || scheduleACurrentLoaded || (scheduleAIsNew && Boolean(ftwReview?.schedule_a_records?.length));
  const scheduleABrokersReady = (
    (brokerRoster ? (brokerRoster.mode === "REPLACE" || brokerRoster.write_strategy === "MERGE")
      : !scheduleABrokerRows.length && ftwReview?.schedule_a_broker_match_complete !== false)
    && (brokerRoster?.write_strategy === "MERGE" || brokerValidationIssues.length === 0)
  );
  const form5500SafetyReady = !expectsForm5500Current || form5500CurrentLoaded;
  const bringForwardRequired = Boolean(ftwReview?.bring_forward_required);
  const ftwCurrentLoaded = Boolean(
    ftwReview?.configured &&
    ftwReview.current_query_success &&
    ftwReview.current_query_complete !== false &&
    ftwReview.current_year_exists &&
    !bringForwardRequired &&
    (form5500CurrentLoaded || scheduleACurrentLoaded),
  );
  const ftwUpdateFailed = Boolean(ftwReview?.active_failure || ftwReview?.status === "UPDATE_FAILED");
  const ftwUpdateUnknown = ftwReview?.status === "UPDATE_UNKNOWN";
  const autoFtwQueryBusy = filing?.status === "QUERYING_FTW_CURRENT";
  const ftwInteractionBusy = ftwBusy || autoFtwQueryBusy;
  const decisionBusy = Boolean(decisionAction);
  const fieldDecisionInteractionBusy = ftwInteractionBusy || xmlBusy || retryBusy || decisionBusy;
  const reviewInteractionBusy = fieldDecisionInteractionBusy || fieldSavingIds.size > 0
    || Boolean(filing?.processing_summary?.is_reprocessing && ["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing.processing_summary.extraction_status || ""));
  const showFtwSendAction = true;
  const hasPendingFtwUpdate = Boolean(
    ftwReview?.update_xml_5500?.includes("DOL5500Data")
    || ftwReview?.update_xml_schedule_a?.includes("DOLScheduleAData"),
  );
  const ftwReadyToSend = true; // Selection/target checks happen on send, not on unrelated review counts.
  const scheduleAUpdateIncluded = Boolean(
    ftwReview?.update_xml_schedule_a?.includes("DOLScheduleAData"),
  );
  const currentScheduleARecordCount = ftwReview?.schedule_a_records?.length || 0;
  const scheduleARecordCount = currentScheduleARecordCount + (
    scheduleAUpdateIncluded && scheduleAIsNew ? 1 : 0
  );
  const preservedScheduleARecordCount = scheduleAUpdateIncluded
    ? Math.max(0, currentScheduleARecordCount - (scheduleAIsNew ? 0 : 1))
    : currentScheduleARecordCount;
  const unchangedScheduleARecords = useMemo<ScheduleAIdentitySummary[]>(() => {
    if (!scheduleAUpdateIncluded) return [];
    const selectedSequence = textValue(ftwReview?.schedule_a_match?.ftw_seq_no);
    return (ftwReview?.schedule_a_records || [])
      .filter((record) => scheduleAIsNew || textValue(record.ftw_seq_no) !== selectedSequence)
      .map((record) => {
        const values = record.query_results && typeof record.query_results === "object"
          ? record.query_results as Record<string, unknown>
          : {};
        return {
          carrier: textValue(record.carrier) || textValue(values.InsCarrierName) || "Carrier not provided",
          carrierEin: textValue(record.carrier_ein) || textValue(values.InsCarrierEIN) || "Not provided",
          contract: textValue(record.contract) || textValue(values.InsContractNum) || "Not provided",
          sequence: textValue(record.ftw_seq_no) || "New",
        };
      });
  }, [ftwReview?.schedule_a_match, ftwReview?.schedule_a_records, scheduleAIsNew, scheduleAUpdateIncluded]);
  const schemaIssueCount = (ftwReview?.schema_validation_results || []).reduce(
    (total, result) => total + (result.issues?.length || 0),
    0,
  );
  const sendWarningCount = actionRequiredCount + schemaIssueCount;
  const foundCount = extracted.length;
  const totalFields = reviewRelevantFields.filter((field) => field.priority !== "IGNORE").length;
  const displayFileName = formatFilingDisplayName(filing?.file_name || "");
  const isProcessing = isProcessingStatus(filing?.status ?? "UPLOADED");
  const scheduleMatch = formatScheduleAMatch(filing?.ftw_review?.schedule_a_match);
  const lookup = filing?.ftw_review?.plan_lookup || null;
  const clientError = filing?.ftw_review?.active_failure_client_error || filing?.ftw_review?.client_error || null;
  const filingClientError = filing?.status === "FAILED" && filing.error_message ? clientErrorFromRaw(filing.error_message, "Processing") : null;
  const ftwFailed = !bringForwardRequired && Boolean(clientError || ftwUpdateFailed || ftwUpdateUnknown);
  const scheduleCandidates = ftwReview?.schedule_a_candidates || [];
  const scheduleSelectionRequired = scheduleCandidates.length > 0 && !ftwReview?.schedule_a_match;

  useEffect(() => {
    if (!toast || toast.sticky) return;
    const timer = window.setTimeout(() => setToast(null), 6500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  function focusValidationIssue(fieldId?: string | null, fieldLabel?: string) {
    if (!fieldId) {
      document.getElementById("schedule-a-broker-rows")?.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    const target = allReviewRows.find((row) => row.fieldId === fieldId);
    setActiveTab("ALL");
    setStatusFilter("ALL");
    setPriorityFilter("ALL");
    setSectionFilter("ALL");
    setFormFilter("ALL");
    setContractTypeFilter("ALL");
    setShowExcludedFields(Boolean(target && !reviewRows.some((row) => row.fieldId === fieldId)));
    setSearch(fieldLabel || target?.label || "");
    setSelectedFieldId(fieldId);
    window.setTimeout(() => {
      document.querySelector(`[data-field-id="${fieldId}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 100);
  }

  async function saveField(fieldId: string, proposedValue: string, options: FieldSaveOptions = {}) {
    if (!id || !filing || fieldSaveRequests.current.has(fieldId) || fieldSavingIds.has(fieldId)) return false;
    fieldSaveRequests.current.add(fieldId);
    setFieldSavingIds((current) => new Set(current).add(fieldId));
    let queued = false;
    setToast(null);
    try {
      const result = await updateField(id, fieldId, proposedValue, { markMissing: options.markMissing, decision: options.decision,
        expectedRevision: filing.fields.find((field) => field.id === fieldId)?.decision_revision ?? 0 });
      if ("operation_id" in result) {
        queued = true;
        setFieldOperations((current) => ({ ...current, [fieldId]: result.operation_id }));
        setFiling((current) => current ? { ...current, fields: current.fields.map((field) => field.id === fieldId ? {
          ...field, decision_revision: result.revision, pending_decision_id: result.operation_id,
        } : field) } : current);
        setToast({ tone: "success", title: "Choice received", message: "Your choice is queued for verification. You can continue with other fields." });
        return true;
      }
      setFieldValidationErrors((current) => {
        const next = { ...current };
        delete next[fieldId];
        return next;
      });
      setFiling((current) => current ? {
        ...current,
        ftw_review: mergeFieldDecisionReview(current.ftw_review, result.ftw_review, fieldId),
        proposed_xml: result.proposed_xml,
        fields: current.fields.map((field) => field.id === fieldId ? result.field : field),
      } : current);
      setSendValidationNotice(null);
      setToast({
        tone: "success",
        title: options.successTitle || (options.markMissing ? "Field marked missing" : "Field decision saved"),
        message: options.successMessage || (options.markMissing
          ? "This field will remain excluded until a value is entered."
          : "The proposed FT Williams value has been updated."),
      });
      return true;
    } catch (error) {
      if (error instanceof FieldDecisionUnconfirmedError) {
        setToast({ tone: "warning", title: "Save confirmation pending", message: error.message, sticky: true });
        // A lost response may still have accepted a durable command. Discover
        // it from the server rather than labelling the choice as a failed save.
        void getFiling(id).then(setFiling).catch(() => undefined);
        return false;
      }
      const validationMessage = error instanceof Error ? error.message : "Please correct this value.";
      setFieldValidationErrors((current) => ({ ...current, [fieldId]: validationMessage }));
      setSelectedFieldId(fieldId);
      setToast({
        tone: "error",
        title: "Field decision was not saved",
        message: validationMessage,
      });
      return false;
    } finally {
      fieldSaveRequests.current.delete(fieldId);
      if (!queued) setFieldSavingIds((current) => { const next = new Set(current); next.delete(fieldId); return next; });
    }
  }

  useEffect(() => {
    setFieldOperations({}); setFieldSavingIds(new Set()); fieldSaveRequests.current.clear();
  }, [id]);

  useEffect(() => {
    const pending = (filing?.fields ?? []).filter((field) => field.pending_decision_id);
    if (!pending.length) return;
    setFieldOperations((current) => {
      const next = { ...current }; let changed = false;
      for (const field of pending) if (next[field.id] !== field.pending_decision_id) { next[field.id] = field.pending_decision_id!; changed = true; }
      return changed ? next : current;
    });
    setFieldSavingIds((current) => {
      if (pending.every((field) => current.has(field.id))) return current;
      return new Set([...current, ...pending.map((field) => field.id)]);
    });
  }, [filing?.fields]);

  useEffect(() => {
    if (!id || !Object.keys(fieldOperations).length) return;
    let cancelled = false; let busy = false;
    const poll = async () => {
      if (busy) return; busy = true;
      try {
        await Promise.all(Object.entries(fieldOperations).map(async ([fieldId, operationId]) => {
          try {
            const result = await getFieldDecision(id, operationId);
            if (cancelled || !["SAVED", "FAILED"].includes(result.state)) return;
            setFiling((current) => current ? { ...current,
              ftw_review: result.state === "SAVED" ? mergeFieldDecisionReview(current.ftw_review, result.ftw_review, fieldId) : current.ftw_review,
              proposed_xml: result.proposed_xml ?? current.proposed_xml,
              fields: current.fields.map((field) => field.id === fieldId ? { ...(result.field ?? field), pending_decision_id: null } : field),
            } : current);
            if (result.state === "FAILED") {
              const error = result.error || "Your choice could not be verified. Refresh and retry.";
              setFieldValidationErrors((current) => ({ ...current, [fieldId]: error }));
              setToast({ tone: "error", title: "Choice was not applied", message: error });
            } else {
              setFieldValidationErrors((current) => { const next = { ...current }; delete next[fieldId]; return next; });
              setToast({ tone: "success", title: "Field decision saved", message: "Your choice was verified and saved." });
            }
            setFieldOperations((current) => { const next = { ...current }; delete next[fieldId]; return next; });
            setFieldSavingIds((current) => { const next = new Set(current); next.delete(fieldId); return next; });
          } catch { /* A connection interruption leaves durable work pending, not falsely failed. */ }
        }));
      } finally { busy = false; }
    };
    void poll(); const timer = window.setInterval(() => void poll(), 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [id, fieldOperations]);

  async function decide(action: "reject") {
    if (!id) return;
    await rejectFiling(id, reason);
    setFiling(await getFiling(id));
  }


  async function rejectDecision() {
    setDecisionAction("reject");
    setToast(null);
    try {
      await decide("reject");
      setToast({
        tone: "success",
        title: "Filing rejected",
        message: `${displayFileName} was returned for correction.`,
      });
    } catch (error) {
      setToast({
        tone: "error",
        title: "Could not reject filing",
        message: error instanceof Error ? error.message : "The filing could not be rejected.",
      });
    } finally {
      setDecisionAction(null);
    }
  }

  function reviewBlockingFields() {
    setActiveTab(!needsDecisionRows.length && !planYearConflictRequired && !brokerActionRequiredCount && (stagedRowCount || brokerUpdatesPending) ? "WILL_UPDATE" : "NEEDS_DECISION");
    setStatusFilter("ALL");
    setPriorityFilter("ALL");
    setSectionFilter("ALL");
    setFormFilter("ALL");
    setContractTypeFilter("ALL");
    const target = planYearConflictRequired ? "plan-year-conflict"
      : actionRequiredRows.length ? "filing-review-table"
      : brokerActionRequiredCount || brokerUpdatesPending ? "schedule-a-broker-rows" : "filing-review-table";
    window.requestAnimationFrame(() => document.getElementById(target)?.scrollIntoView({ behavior: "smooth", block: "start" }));
  }

  function editAllFields() {
    setActiveTab("ALL");
    resetFilters();
    window.requestAnimationFrame(() => document.getElementById("filing-review-table")?.scrollIntoView({ behavior: "smooth", block: "start" }));
  }

  // Auto-refresh FTW data when the user returns from the FT Williams tab after
  // opening Bring Forward, instead of requiring a manual "Refresh FTW Data" click.
  useEffect(() => {
    function handleReturnFromFtw() {
      if (document.visibilityState !== "visible") return;
      if (!bringForwardOpenedRef.current || ftwBusy) return;
      bringForwardOpenedRef.current = false;
      setToast({
        tone: "success",
        title: "Refreshing FT Williams data",
        message: "Checking whether the current-year record now exists after Bring Forward.",
      });
      void prepareFtw(true);
    }
    document.addEventListener("visibilitychange", handleReturnFromFtw);
    window.addEventListener("focus", handleReturnFromFtw);
    return () => {
      document.removeEventListener("visibilitychange", handleReturnFromFtw);
      window.removeEventListener("focus", handleReturnFromFtw);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ftwBusy, id]);

  async function prepareFtw(sendQueries: boolean) {
    if (!id) return;
    setTimedOutFtwRequest(null);
    setFtwBusy(true);
    setMessage("");
    try {
      const result = await prepareFTWilliamsReview(id, sendQueries);
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setSendValidationNotice(null);
      if (sendQueries && result.ftw_review.current_year_exists && !result.ftw_review.bring_forward_required) {
        setToast({
          tone: "success",
          title: "Current-year FTW data loaded",
          message: `FT Williams ${result.ftw_review.year || "current-year"} data is ready for comparison.`,
        });
      } else if (sendQueries && result.ftw_review.bring_forward_required) {
        setToast({
          tone: "error",
          title: "Bring Forward still required",
          message: "The current-year FTW record is still missing. Complete Bring Forward in FT Williams, then refresh again.",
        });
      } else if (sendQueries) {
        const queryStatus = ftwQueryStatusContent(result.ftw_review);
        setToast({
          tone: "error",
          title: queryStatus?.title || "FT Williams query was not completed",
          message: queryStatus?.message || "FT Williams did not return usable current filing data.",
          reason: queryStatus?.reason,
          nextAction: queryStatus?.nextAction || "Confirm the plan match and retry the query.",
          code: result.ftw_review.client_error?.code,
          sticky: true,
        });
      }
    } catch (error) {
      const queryError = error instanceof ApiRequestError ? error.clientError : undefined;
      if (error instanceof ApiRequestError && error.status === 504) {
        setTimedOutFtwRequest({filingId: id, previousReceiptId: filing?.ftw_review?.update_receipt?.receipt_id || null});
      }
      setToast({
        tone: "error",
        title: queryError?.title || "FT Williams refresh needs attention",
        message: queryError?.message || (error instanceof Error ? error.message : "Current FT Williams data could not be refreshed."),
        reason: queryError?.reason,
        nextAction: queryError?.next_action || "Confirm the plan match and retry the query.",
        code: queryError?.code,
        sticky: true,
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function openFtwBringForward() {
    if (!id) return;
    const ftwWindow = window.open("about:blank", "_blank");
    if (ftwWindow) ftwWindow.opener = null;
    setFtwBusy(true);
    setMessage("");
    try {
      const result = await getFTWilliamsBringForwardLink(id);
      if (ftwWindow) ftwWindow.location.href = result.url;
      else window.open(result.url, "_blank", "noopener,noreferrer");
      bringForwardOpenedRef.current = true;
      setToast({
        tone: "success",
        title: "FT Williams opened",
        message: result.plan_specific
          ? "Complete FTW's native Bring Forward action and return here - FTW data will refresh automatically."
          : "Select the plan in FT Williams, complete Bring Forward, then return here - FTW data will refresh automatically.",
      });
    } catch (error) {
      ftwWindow?.close();
      setToast({
        tone: "error",
        title: "Could not open FT Williams",
        message: error instanceof Error ? error.message : "The FT Williams page could not be opened.",
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function saveFtwManualMatch(payload: {
    customer_id?: string;
    plan_id?: string;
    ftw_customer_id?: string;
    ftw_plan_id?: string;
    ftw_browser_customer_id?: string;
    ftw_browser_plan_id?: string;
    ftw_plan_url?: string;
    year?: string;
  }) {
    if (!id) return;
    setFtwBusy(true);
    setMessage("");
    try {
      await saveManualFTWilliamsMatch(id, payload);
      setFiling(await getFiling(id));
    } catch (error) {
      setToast({
        tone: "error",
        title: "FT Williams match was not saved",
        message: error instanceof Error ? error.message : "Check the plan identifiers and try again.",
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function selectFtwScheduleMatch(payload: {
    ftw_seq_no?: string;
    carrier?: string;
    carrier_ein?: string;
    contract?: string;
    create_new?: boolean;
    schedule_desc?: string;
  }) {
    if (!id) return;
    setFtwBusy(true);
    setMessage("");
    try {
      await selectFTWilliamsScheduleAMatch(id, { ...payload, confirm_new_target: payload.create_new === true });
      setFiling(await getFiling(id));
    } catch (error) {
      setToast({
        tone: "error",
        title: "Schedule A was not selected",
        message: error instanceof Error ? error.message : "Check the FT Williams Schedule A and try again.",
      });
    } finally {
      setFtwBusy(false);
    }
  }

  function openFtwPlanMatch() {
    setShowTechnicalDrawer(true);
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        document.getElementById("ftw-plan-match-form")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  }

  async function confirmAutomatedBringForward() {
    if (!id) return;
    if (filing?.automation_validation_run_id) return;
    setShowBringForwardConfirm(false);
    setFtwBusy(true);
    setToast(null);
    try {
      await confirmFTWilliamsBringForward(id);
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setToast({
        tone: "success",
        title: "Bring Forward confirmed",
        message: "The local agent will use only the confirmed FT Williams plan and year.",
      });
    } catch (error) {
      setToast({
        tone: "error",
        title: "Bring Forward was not started",
        message: error instanceof Error ? error.message : "The confirmed plan could not be queued safely.",
        sticky: true,
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function reconcileStaleBringForward(resolution: "VERIFY_CURRENT" | "RESET_FAILED") {
    if (!id) return;
    setFtwBusy(true);
    setToast(null);
    try {
      await reconcileFTWilliamsBringForward(
        id,
        resolution,
        resolution === "RESET_FAILED" ? "Operator confirmed the previous Bring Forward attempt did not complete." : "Operator verified the current FT Williams data.",
      );
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setToast({
        tone: "success",
        title: resolution === "RESET_FAILED" ? "Bring Forward retry authorized" : "Bring Forward state verified",
        message: "FT Williams data was reconciled and the automation workflow was refreshed.",
      });
    } catch (error) {
      setToast({
        tone: "error",
        title: "Bring Forward reconciliation failed",
        message: error instanceof Error ? error.message : "The FT Williams state could not be reconciled.",
        sticky: true,
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function resolvePlanYearConflict(resolution: "USE_WORKSHEET" | "KEEP_FTW") {
    if (!id) return;
    setFtwBusy(true);
    setToast(null);
    try {
      await resolveFTWilliamsPlanYearConflict(id, resolution);
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setToast({
        tone: "success",
        title: "Plan year confirmed",
        message: resolution === "USE_WORKSHEET"
          ? "The worksheet dates will update Form 5500 and every attached Schedule A."
          : "The current FT Williams dates will be kept across Form 5500 and every attached Schedule A.",
      });
    } catch (error) {
      setToast({
        tone: "error",
        title: "Plan year was not confirmed",
        message: error instanceof Error ? error.message : "Choose the correct plan-year dates and try again.",
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function saveScheduleABrokerMatch(extractedIndex: number, ftwIndex?: number, createNew = false) {
    if (!id || !ftwReview) return;
    setFtwBusy(true);
    setToast(null);
    try {
      const decisions = (ftwReview.schedule_a_broker_matches || [])
        .filter((match) => match.status === "CONFIRMED" || match.status === "CONFIRMED_NEW")
        .filter((match) => match.extracted_index !== extractedIndex)
        .map((match) => ({
          extracted_index: match.extracted_index,
          ftw_index: match.ftw_index ?? undefined,
          create_new: match.status === "CONFIRMED_NEW",
        }));
      decisions.push({ extracted_index: extractedIndex, ftw_index: ftwIndex, create_new: createNew });
      await setFTWilliamsScheduleABrokerMatches(id, decisions);
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setToast({
        tone: "success",
        title: "Broker match saved",
        message: createNew ? "The broker will be added as a new FT Williams row." : "The broker is linked to the selected FT Williams row.",
      });
    } catch (error) {
      setToast({
        tone: "error",
        title: "Broker match was not saved",
        message: error instanceof Error ? error.message : "Select a different FT Williams broker row and try again.",
      });
    } finally {
      setFtwBusy(false);
    }
  }

  async function saveScheduleABrokerRows(
    rows: ScheduleABrokerRow[],
    action: "edited" | "excluded",
    editedIndex?: number,
  ): Promise<boolean> {
    if (!id) return false;
    setFtwBusy(true);
    setToast(null);
    try {
      await updateFTWilliamsScheduleABrokerRows(id, rows, editedIndex, action);
      const updated = await getFiling(id);
      setFiling(updated);
      previousFilingRef.current = updated;
      setToast({
        tone: "success",
        title: action === "edited" ? "Broker row updated" : "Broker row excluded",
        message: "The FT Williams preview was rebuilt. Review the source broker list and its verification status before sending.",
      });
      return true;
    } catch (error) {
      setToast({
        tone: "error",
        title: action === "edited" ? "Broker row was not updated" : "Broker row was not excluded",
        message: error instanceof Error ? error.message : "Check the broker values and try again.",
      });
      return false;
    } finally {
      setFtwBusy(false);
    }
  }

  async function refreshBrokerRosterReview() {
    if (!id) throw new Error('Filing not found');
    setFtwBusy(true);
    try {
      const { ftw_review } = await loadFTWilliamsBrokerReviewContext(id);
      const updated = await getFiling(id);
      setFiling(updated); previousFilingRef.current = updated;
      return ftw_review;
    } finally { setFtwBusy(false); }
  }

  async function saveBrokerRosterReview(rows: ScheduleABrokerRow[], review: BrokerRosterReviewRequest): Promise<boolean> {
    if (!id) return false;
    setFtwBusy(true); setToast(null);
    try {
      await updateFTWilliamsScheduleABrokerRows(id, rows, undefined, "reviewed", review);
      const updated = await getFiling(id);
      setFiling(updated); previousFilingRef.current = updated;
      setToast({ tone: "success", title: "Broker review saved",
        message: "The complete list was saved. Normal automatic processing resumes only when all filing reviews pass." });
      return true;
    } catch (error) {
      setToast({ tone: "error", title: "Broker review was not saved",
        message: error instanceof Error ? error.message : "Review the values and try again." });
      return false;
    } finally { setFtwBusy(false); }
  }

  async function saveBrokerIdentityReview(request: BrokerIdentityReviewRequest): Promise<FTWilliamsReview | null> {
    if (!id) return null;
    setFtwBusy(true); setToast(null);
    try {
      const { ftw_review } = await saveFTWilliamsBrokerIdentityReview(id, request);
      const updated = await getFiling(id);
      setFiling(updated); previousFilingRef.current = updated;
      setToast({ tone: 'success', title: 'Identity confirmation saved', message: 'Review the final broker list, then Approve. Saving this choice did not send an FTWilliam update.' });
      return ftw_review;
    } catch (error) {
      setToast({ tone: 'error', title: 'Identity confirmation was not saved', message: error instanceof Error ? error.message : 'Review the identity choice and try again.' });
      return null;
    } finally { setFtwBusy(false); }
  }

  async function sendFtwUpdate() {
    if (!id || ftwSendInFlightRef.current || pendingFtwSend) return;
    if (filing?.automation_validation_run_id) return;
    ftwSendInFlightRef.current = true;
    setTimedOutFtwRequest(null);
    setFtwBusy(true);
    setFtwSendBusy(true);
    setMessage("");
    setToast(null);
    try {
      const signature = JSON.stringify([id, selectedSendFieldIds.map(fieldId => {
        const field = filing?.fields.find(row => row.id === fieldId);
        return [fieldId, field?.proposed_value, field?.decision_revision];
      }), includeSendBrokerUpdates, reason, includeSendBrokerUpdates ? filing?.schedule_a_broker_rows : null]);
      if (ftwSendRequestRef.current?.signature !== signature) {
        ftwSendRequestRef.current = { signature, id: crypto.randomUUID() };
      }
      const sendResult = await sendApprovedFTWilliamsUpdate(id, {
        request_id: ftwSendRequestRef.current.id,
        reason,
        refresh_current_before_update: true,
        run_edit_checks: true,
        selected_field_ids: selectedSendFieldIds,
        include_broker_updates: includeSendBrokerUpdates,
      });
      if (sendResult.operation_id) {
        const updated = await getFiling(id);
        const queued = { ...updated, ftw_send_operation_id: sendResult.operation_id,
          ftw_send_operation_state: sendResult.state || "QUEUED" };
        setFiling(queued); previousFilingRef.current = queued;
        setToast(sendResult.state === "SUCCEEDED"
          ? { tone: "success", title: "FT Williams update verified", message: "The selected changes were checked against saved FT Williams values." }
          : ["FAILED", "STALE"].includes(sendResult.state || "")
            ? { tone: "warning", title: "Queued update needs refreshing", message: "Refresh this filing to check the latest values before sending again." }
            : { tone: "info", title: "Update queued", message: "Your selected update will run automatically. You can continue reviewing other fields." });
        if (["SUCCEEDED", "FAILED", "STALE"].includes(sendResult.state || "")) ftwSendRequestRef.current = null;
        return;
      }
      const sentReview = sendResult.ftw_review;
      const updatedFiling = await getFiling(id);
      setFiling(updatedFiling);
      if (!sentReview || !isVerifiedFTWilliamsSubmission(sentReview)) {
        const confirmed = sentReview?.update_confirmed_count || 0;
        const remaining = sentReview?.update_remaining_count || 0;
        const failure = sentReview?.active_failure_client_error || sentReview?.client_error;
        setToast({
          tone: confirmed ? "warning" : "error",
          title: confirmed ? "FT Williams partially updated" : "FT Williams needs attention",
          message: confirmed
            ? `${confirmed} field${confirmed === 1 ? "" : "s"} updated — ${remaining} need${remaining === 1 ? "s" : ""} review.`
            : failure?.message || "The latest FT Williams values were refreshed. Review the remaining field issue below.",
          reason: failure?.reason,
          nextAction: failure?.next_action,
          code: failure?.code,
        });
        return;
      }
      const updateCount = sentReview.update_confirmed_count || sentReview.update_attempted_count || 0;
      const validationOutcome = ftwEditCheckOutcome(sentReview);
      setToast({
        tone: validationOutcome?.tone === "attention" ? "warning" : "success",
        title: "FT Williams updated successfully",
        message: validationOutcome?.summary || (updateCount
          ? `${updateCount} field${updateCount === 1 ? "" : "s"} verified. Current FTW values are now refreshed.`
          : "Current FTW values were refreshed and verified successfully."),
        sticky: true,
      });
      setSendValidationNotice(null);
    } catch (error) {
      if (error instanceof FTWSendUnconfirmedError) {
        setToast({ tone: "info", title: "Checking update progress", message: error.message });
        const updated = await getFiling(id).catch(() => null);
        if (updated) { setFiling(updated); previousFilingRef.current = updated; }
        return;
      }
      ftwSendRequestRef.current = null;
      const errorMessage = error instanceof Error ? error.message : "Could not send selected FT Williams changes";
      const failure = error instanceof ApiRequestError
        ? error.clientError
        : clientErrorFromRaw(errorMessage, "FT Williams");
      if (error instanceof ApiRequestError && error.status === 504) {
        setTimedOutFtwRequest({filingId: id, previousReceiptId: filing?.ftw_review?.update_receipt?.receipt_id || null});
      }
      const searchableError = [
        errorMessage,
        failure?.reason,
        ...(failure?.rejected_fields || []).flatMap((field) => [field.label, field.tag]),
      ].filter(Boolean).join(" ");
      const validationNotice = sendValidationNoticeFromError(searchableError, allReviewRows);
      if (validationNotice) setSendValidationNotice(validationNotice);
      setToast({
        tone: "error",
        title: failure?.title || (validationNotice ? "Fix the highlighted issue" : "FT Williams needs attention"),
        message: validationNotice?.fieldLabel
          ? `${validationNotice.fieldLabel} is preventing this update. Use Fix issue below for the exact reason.`
          : failure?.message || errorMessage,
        reason: failure?.reason || (!failure ? errorMessage : null),
        nextAction: failure?.next_action || "Review the reason, correct the affected value, and retry Send to FT Williams.",
        code: failure?.code || (error instanceof ApiRequestError ? `HTTP_${error.status}` : "CLIENT_REQUEST_FAILED"),
        sticky: true,
      });
    } finally {
      void refreshFTWilliamsFailures().catch(() => undefined);
      ftwSendInFlightRef.current = false;
      setFtwBusy(false);
      setFtwSendBusy(false);
    }
  }

  function requestFtwSend() {
    if (filing?.automation_validation_run_id) {
      setToast({ tone: "error", title: "Validation only", message: "FT Williams updates are suppressed while this filing is being validated." });
      return;
    }
    setSelectedSendFieldIds(sendableUpdateRows.flatMap((row) => row.fieldId ? [row.fieldId] : []));
    setIncludeSendBrokerUpdates(Boolean(brokerRoster && (brokerRoster.mode === "REPLACE" || brokerRoster.write_strategy === "MERGE") && brokerRoster.destination_ready !== false));
    setShowTechnicalDrawer(false);
    setShowFtwSendConfirm(true);
  }

  async function viewFtwAuditPdf() {
    if (!id || auditPdfInFlightRef.current) return;
    auditPdfInFlightRef.current = true;
    setAuditPdfBusy(true);
    try {
      await openFTWilliamsAuditPDF(id);
    } catch (error) {
      setToast({
        tone: "error",
        title: "Verified PDF is unavailable",
        message: error instanceof Error ? error.message : "Generate the FT Williams evidence again.",
      });
    } finally {
      auditPdfInFlightRef.current = false;
      setAuditPdfBusy(false);
    }
  }

  async function rebuildXml() {
    if (!id || !filing) return;
    setXmlBusy(true);
    try {
      const result = await regenerateXml(id);
      setFiling({ ...filing, proposed_xml: result.proposed_xml });
    } catch (error) {
      setToast({ tone: "error", title: "XML preview failed", message: error instanceof Error ? error.message : "The XML preview could not be generated." });
    } finally {
      setXmlBusy(false);
    }
  }

  async function retryFailedExtraction() {
    if (!id || retryInFlightRef.current) return;
    retryInFlightRef.current = true;
    setRetryBusy(true);
    try {
      await retryExtraction(id);
      setFiling(await getFiling(id));
      setPollVersion((value) => value + 1);
    } catch (error) {
      setToast({ tone: "error", title: "Extraction retry failed", message: error instanceof Error ? error.message : "Extraction could not be restarted." });
    } finally {
      retryInFlightRef.current = false;
      setRetryBusy(false);
    }
  }

  async function reEvaluateWithLatestRules() {
    if (!id) return;
    setRulesBusy(true);
    setMessage("");
    setToast(null);
    try {
      const result = await reEvaluateFilingRules(id);
      setFiling(await getFiling(id));
      setToast({
        tone: "success",
        title: "Rules re-evaluated",
        message: `${result.field_count} fields were remapped with rule set ${result.field_rule_set_version}. EyeLevel was not run again.`,
      });
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : "Rules could not be re-evaluated.";
      setToast({ tone: "error", title: "Re-evaluation failed", message: errorMessage });
    } finally {
      setRulesBusy(false);
    }
  }

  function resetFilters() {
    setSearch("");
    setStatusFilter("ALL");
    setPriorityFilter("ALL");
    setSectionFilter("ALL");
    setFormFilter("ALL");
    setContractTypeFilter("ALL");
  }

  async function setProposedValue(row: ReviewDecisionRow, value: string, options: FieldSaveOptions = {}) {
    if (!row.fieldId) return;
    await saveField(row.fieldId, value, options);
  }

  if (message && !filing) return <div className="card card-pad">{message}</div>;
  if (!filing) return <FilingReviewSkeleton />;
  if (filing.schedule_a_grouping_state || filing.schedule_a_group_ids?.length) {
    return <ScheduleAGroupOverview filing={filing} busy={reviewInteractionBusy}
      onRefresh={() => prepareFtw(true)} toast={toast ? <ReviewToastMessage toast={toast} onClose={() => setToast(null)} /> : null} />;
  }

  const queryStatus = ftwQueryStatusContent(ftwReview);
  const validationIssueCount = sendValidationNotice?.issueCount || hardValidationBlockerCount;
  const statusNeedsAttention = Boolean(queryStatus || validationIssueCount || planYearConflictRequired || (showFtwSendAction && ftwReview?.ftw_editable === false));

  return (
    <div className="review-page approval-workspace-page">
      {filing.schedule_a_parent_filing_id ? <div className="card card-pad">
        <Link to={`/filings/${filing.schedule_a_parent_filing_id}`}>View all Schedule As in this upload</Link>
        {filing.schedule_a_source_group ? <span> · Original pages {filing.schedule_a_source_group.pages.join(", ")}</span> : null}
      </div> : null}
      {toast ? <ReviewToastMessage toast={toast} onClose={() => setToast(null)} /> : null}

      <FilingProcessingNotice filing={filing} busy={retryBusy || reviewInteractionBusy} onRetry={() => void retryFailedExtraction()} />

      <main className="approval-workspace">
        <AttachmentCountNotice status={filing.ftw_review?.schedule_a_attachment_count} />
        <div className="workflow-command-center">
          <AutomationWorkflowNotice
            filing={filing}
            localAgentStatus={localAgentStatus}
            decisionLabels={actionRequiredLabels}
            onReview={reviewBlockingFields}
          />

          <div className="manual-ftw-send-toolbar">
          <details open className="review-workflow-disclosure">
            <summary><ListChecks size={15} /> Workflow progress <ChevronDown size={14} /></summary>
            <WorkflowStepper
              filing={filing}
              ftwReadyToSend={ftwReadyToSend}
              needsDecisionCount={actionRequiredCount}
              onStepSelect={setActiveWorkflowStep}
            />
          </details>
          {verifiedUpdateComplete ? (
            <span className="automation-no-action"><CheckCircle2 size={16} /> FT Williams verified</span>
          ) : verifiedNoChangeComplete ? (
            <span className="automation-no-action"><CheckCircle2 size={16} /> No changes needed</span>
          ) : (
            <button className="button" type="button" disabled={reviewInteractionBusy || Boolean(filing.automation_validation_run_id)} onClick={requestFtwSend}>
              {ftwSendBusy ? <InlineLoader label="Sending to FT Williams" /> : <><ShieldCheck size={16} /> Send to FT Williams</>}
            </button>
          )}
          </div>
        </div>

        {verifiedUpdateComplete && ftwReview ? (
          <FTWUpdateSuccessNotice
            auditPdfBusy={auditPdfBusy}
            onViewAuditPDF={viewFtwAuditPdf}
            review={ftwReview}
            reviewNoteCount={actionRequiredCount}
          />
        ) : null}

        {isProcessing && !fields.length ? (
          <ProcessingPanel filing={filing} />
        ) : filing.status === "FAILED" && !fields.length ? (
          <ExtractionFailurePanel busy={retryBusy} onRetry={retryFailedExtraction} />
        ) : automationNeedsNoOperatorAction(filing, actionRequiredCount) && !showAdvancedReview ? (
          <AutomationSimpleSummary
            filing={filing}
            foundCount={foundCount}
            totalFields={totalFields}
            willUpdateCount={sendableUpdateRows.length}
            onOpenAdvancedReview={() => setShowAdvancedReview(true)}
          />
        ) : (
          <section className="approval-decision-table-shell approval-preview-shell" id="filing-review-table">
            <div className="approval-table-head compact-review-header">
              <div className="compact-review-file">
                <strong>{displayFileName}</strong>
              </div>
              <div className="compact-review-meta" aria-label="Filing review summary">
                <span><small>Fields found</small><strong>{foundCount} / {totalFields || 61}</strong></span>
                <span><small>{verifiedUpdateComplete ? "Review notes" : "Needs review"}</small><strong>{actionRequiredCount}</strong></span>
                <span><small>FTW match</small><strong>{scheduleAMatchLabel}</strong></span>
              </div>
              <div className="compact-review-toolbar">
              {automationNeedsNoOperatorAction(filing, actionRequiredCount) ? (
                <span className="automation-no-action"><ShieldCheck size={16} /> No action required</span>
              ) : automationRequiresOperatorAction(filing, actionRequiredCount) ? (
                <AutomationExceptionActions
                  busy={reviewInteractionBusy}
                  nextAction={filing.automation_next_action}
                  onOpenBringForward={openFtwBringForward}
                  onConfirmBringForward={() => setShowBringForwardConfirm(true)}
                  onOpenTechnical={() => setShowTechnicalDrawer(true)}
                  onResolve={reviewBlockingFields}
                  onRetry={() => prepareFtw(true)}
                />
              ) : (
                <ReviewPrimaryActions
                  bringForwardRequired={bringForwardRequired}
                  busy={reviewInteractionBusy}
                  decisionAction={decisionAction}
                  filingStatus={filing.status}
                  showFtwSendAction={showFtwSendAction}
                  ftwReadyToSend={ftwReadyToSend}
                  ftwSendBusy={ftwSendBusy}
                  queryBusy={ftwInteractionBusy}
                  retryBusy={retryBusy}
                  rulesBusy={rulesBusy}
                  xmlBusy={xmlBusy}
                  onOpenBringForward={openFtwBringForward}
                  onPreviewXml={rebuildXml}
                  onQuery={() => prepareFtw(true)}
                  onReEvaluate={reEvaluateWithLatestRules}
                  onReject={rejectDecision}
                  onRetryExtraction={retryFailedExtraction}
                  onSend={requestFtwSend}
                  onOpenTechnical={() => setShowTechnicalDrawer(true)}
                />
              )}
                <button className="button secondary table-filter-button" onClick={resetFilters}><SlidersHorizontal size={14} /> Reset</button>
              </div>
            </div>

            <div className="approval-count-tabs">
              <ReviewCountTab active={activeTab === "NEEDS_DECISION"} icon={<AlertTriangle size={15} />} label={verifiedUpdateComplete ? "Review Notes" : "Decisions Needed"} count={actionRequiredCount - stagedRowCount} onClick={() => setActiveTab("NEEDS_DECISION")} />
              <ReviewCountTab active={activeTab === "WILL_UPDATE"} label="Will Update FTW" count={willUpdateRows.length + Number(brokerUpdatesPending)} onClick={() => setActiveTab("WILL_UPDATE")} />
              <ReviewCountTab active={activeTab === "ALL"} icon={<ListChecks size={15} />} label="All Fields" count={reviewRows.length || totalFields} onClick={() => setActiveTab("ALL")} />
            </div>

            {statusNeedsAttention ? (
              <section className="review-issue-summary" role="status" aria-live="polite">
                <AlertTriangle size={18} aria-hidden="true" />
                <div>
                  <strong>{queryStatus?.title || (planYearConflictRequired ? "Confirm the correct plan-year dates" : ftwReview?.ftw_editable === false ? "FT Williams filing is not editable" : `${validationIssueCount} value${validationIssueCount === 1 ? " needs" : "s need"} correction`)}</strong>
                  <span>{planYearConflictRequired ? "The worksheet and FT Williams have different plan-year dates. Choose the correct period below."
                    : validationIssueCount ? "Review the affected fields and broker rows before continuing." : "Selected changes require a valid, editable FT Williams target."}</span>
                  {stagedRowCount ? <span>{stagedRowCount} staged {stagedRowCount === 1 ? "value needs" : "values need"} source review in Will Update FTW before sending.</span> : null}
                </div>
                <button className="button secondary" type="button" onClick={() => setShowReviewStatus(true)}>Review status details</button>
              </section>
            ) : null}

            {planYearConflictRequired && ftwReview?.plan_year_conflict ? (
              <PlanYearConflictPanel
                busy={reviewInteractionBusy}
                conflict={ftwReview.plan_year_conflict}
                onResolve={resolvePlanYearConflict}
              />
            ) : null}

            {showReviewStatus ? (
              <ReviewStatusDrawer onClose={() => setShowReviewStatus(false)}>
            <FTWQueryStatusBanner
              busy={ftwInteractionBusy}
              onOpenBringForward={() => { setShowReviewStatus(false); void openFtwBringForward(); }}
              onRetry={() => prepareFtw(true)}
              onReconcile={reconcileStaleBringForward}
              onSelectPlan={() => { setShowReviewStatus(false); openFtwPlanMatch(); }}
              staleOperation={(filing.automation_reasons || []).some((reason) => /submitted, verified or uncertain bring forward/i.test(reason))}
              review={ftwReview}
            />

            {showFtwSendAction && ftwReview?.ftw_editable === false ? (
              <FTWEditabilityBanner
                busy={ftwInteractionBusy}
                planUrl={ftwPlanUrl}
                review={ftwReview}
                onRefresh={() => prepareFtw(true)}
              />
            ) : null}

            {sendValidationNotice || hardValidationBlockerCount > 0 ? (
              <FTWValidationBlockerBanner
                count={sendValidationNotice?.issueCount || hardValidationBlockerCount}
                fieldLabel={sendValidationNotice?.fieldLabel || fieldValidationBlockerRows[0]?.label}
                message={sendValidationNotice?.message || fieldValidationBlockerRows[0]?.issue || brokerValidationIssues[0]?.message}
                onFix={() => {
                  const fieldId = sendValidationNotice?.fieldId || fieldValidationBlockerRows[0]?.fieldId;
                  const fieldLabel = sendValidationNotice?.fieldLabel || fieldValidationBlockerRows[0]?.label;
                  setShowReviewStatus(false);
                  focusValidationIssue(fieldId, fieldLabel);
                }}
              />
            ) : null}
            {hardValidationBlockerCount > 1 ? (
              <section aria-label="Fields and broker rows needing correction">
                <ul className="review-status-issue-list">
                  {fieldValidationBlockerRows.map((row) => (
                    <li key={row.fieldId}>
                      <button className="button secondary" type="button" onClick={() => {
                        setShowReviewStatus(false);
                        focusValidationIssue(row.fieldId, row.label);
                      }}>{row.label}</button>
                      {row.issue ? <p>{row.issue}</p> : null}
                    </li>
                  ))}
                  {brokerValidationIssues.map(({ index, message }) => (
                    <li key={`${index}-${message}`}>
                      <button className="button secondary" type="button" onClick={() => {
                        setShowReviewStatus(false);
                        focusValidationIssue();
                      }}>{scheduleABrokerRows[index]?.name || `Broker row ${index + 1}`}</button>
                      <p>{message}</p>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
              </ReviewStatusDrawer>
            ) : null}

            <div className="field-filter-row approval-filter-row">
              <SelectFilter label="Form" value={formFilter} onChange={setFormFilter} options={["SCHEDULE_A", "FORM_5500"]} />
              <SelectFilter label="Contract" value={contractTypeFilter} onChange={(value) => setContractTypeFilter(value as ContractTypeFilter)} options={["EXPERIENCE_RATED", "NONEXPERIENCE_RATED", "NEEDS_REVIEW", "UNKNOWN"]} />
              <SelectFilter label="Status" value={statusFilter} onChange={setStatusFilter} options={["NEEDS_DECISION", "WILL_UPDATE", "SAME", "MISSING", "LOW_CONFIDENCE"]} />
              <SelectFilter label="Priority" value={priorityFilter} onChange={setPriorityFilter} options={["HIGH", "MEDIUM", "LOW"]} />
              <SelectFilter label="Section" value={sectionFilter} onChange={setSectionFilter} options={sectionOptions} />
              {excludedFields.length ? (
                <button className="button secondary" type="button" onClick={() => setShowExcludedFields((current) => !current)}>
                  <Eye size={16} /> {showExcludedFields ? "Hide" : "Show"} excluded fields ({excludedFields.length})
                </button>
              ) : null}
              <label className="table-search compact-table-search">
                <Search size={14} />
                <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search fields..." />
              </label>
            </div>

            <div className="approval-table-wrap">
              <table className="approval-decision-table">
                <thead>
                  <tr>
                    <th>Field</th>
                    <th>Extracted</th>
                    <th>Current FTW</th>
                    <th>Proposed To Send</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {paginatedDisplayRows.map((row) => (
                    <ReviewDecisionTableRow
                      key={row.key}
                      row={row}
                      selected={row.fieldId === selectedFieldId}
                      onInspect={() => row.fieldId ? setSelectedFieldId(row.fieldId) : undefined}
                      onAccept={() => setProposedValue(row, row.extracted, {
                        successTitle: "Extracted value selected",
                        successMessage: `${row.label} is ready for FT Williams review.`,
                      })}
                      onKeepFtw={() => setProposedValue(row, row.currentFtw, {
                        decision: "KEEP_CURRENT",
                        successTitle: "Current FT Williams value kept",
                        successMessage: `${row.label} will keep its current FT Williams value.`,
                      })}
                      disabled={fieldDecisionInteractionBusy || fieldSavingIds.has(row.fieldId || "")}
                      saving={fieldSavingIds.has(row.fieldId || "")}
                      savingLabel={fieldOperations[row.fieldId || ""] ? "Verifying choice" : "Saving choice"}
                    />
                  ))}
                </tbody>
              </table>
            </div>

            {!displayRows.length ? (
              <div className="empty-state">
                <SearchX size={18} />
                {activeTab === "NEEDS_DECISION" && automationRequiresOperatorAction(filing, actionRequiredCount)
                  ? "No field decisions are required. Complete the workflow action above to continue."
                  : activeTab === "WILL_UPDATE" && brokerUpdatesPending ? "Verified broker changes are listed below."
                  : "No fields match this view."}
              </div>
            ) : null}

            <div className="approval-preview-footer">
              <span>
                Showing {displayRows.length ? (reviewPage - 1) * reviewRowsPerPage + 1 : 0}
                -{Math.min(reviewPage * reviewRowsPerPage, displayRows.length)} of {displayRows.length} matching field{displayRows.length === 1 ? "" : "s"}
              </span>
              {reviewTotalPages > 1 ? (
                <nav className="compact-table-pagination" aria-label="Review table pages">
                  <button type="button" disabled={reviewPage === 1} onClick={() => setReviewPage((page) => Math.max(1, page - 1))} aria-label="Previous page">‹</button>
                  {Array.from({ length: reviewTotalPages }, (_, index) => index + 1).map((page) => (
                    <button key={page} type="button" className={page === reviewPage ? "active" : ""} onClick={() => setReviewPage(page)} aria-label={`Page ${page}`}>{page}</button>
                  ))}
                  <button type="button" disabled={reviewPage === reviewTotalPages} onClick={() => setReviewPage((page) => Math.min(reviewTotalPages, page + 1))} aria-label="Next page">›</button>
                </nav>
              ) : null}
            </div>

            {activeTab === "WILL_UPDATE" && brokerUpdatesPending ? (
              <PendingBrokerUpdateSummary review={ftwReview!} rows={scheduleABrokerRows} />
            ) : null}
            {activeTab === "ALL" || (activeTab === "NEEDS_DECISION" && brokerActionRequiredCount > 0) ? (
              <ScheduleABrokerRowsPanel
                busy={ftwBusy}
                currentRows={brokerCurrentRows(ftwReview)}
                roster={brokerRoster}
                onSaveRows={saveScheduleABrokerRows}
                onSaveReview={saveBrokerRosterReview}
                onSaveIdentityReview={saveBrokerIdentityReview}
                onRefreshReview={refreshBrokerRosterReview}
                onReviewDestination={() => setActiveWorkflowStep("FTW_LOADED")}
                rows={scheduleABrokerRows}
              />
            ) : null}
          </section>
        )}

      </main>

      {selectedField ? (
        <FieldReviewModal
          field={selectedField}
          expectedFormat={selectedReviewRow?.validationExpectedFormat}
          validationError={fieldValidationErrors[selectedField.id] || (selectedReviewRow?.validationBlocking ? selectedReviewRow.issue : undefined)}
          onClose={() => setSelectedFieldId(null)}
          onSave={saveField}
          saving={fieldSavingIds.has(selectedField.id)}
        />
      ) : null}


      {showFtwSendConfirm ? (
        <FTWilliamsSendConfirmationModal
          brokerRowCount={scheduleABrokerRows.length}
          brokerReplacementAvailable={brokerRoster?.mode === "REPLACE"}
          busy={ftwSendBusy}
          changedRows={sendableUpdateRows}
          preservedScheduleARecordCount={preservedScheduleARecordCount}
          scheduleARecordCount={scheduleARecordCount}
          scheduleAUpdateIncluded={scheduleAUpdateIncluded}
          unchangedScheduleARecords={unchangedScheduleARecords}
          warningCount={sendWarningCount}
          selectedFieldIds={selectedSendFieldIds}
          includeBrokerUpdates={includeSendBrokerUpdates}
          onToggleField={(fieldId) => setSelectedSendFieldIds((ids) => ids.includes(fieldId) ? ids.filter((id) => id !== fieldId) : [...ids, fieldId])}
          onToggleBrokers={setIncludeSendBrokerUpdates}
          onClose={() => setShowFtwSendConfirm(false)}
          onConfirm={() => {
            setShowFtwSendConfirm(false);
            void sendFtwUpdate();
          }}
          onReviewFields={() => {
            setShowFtwSendConfirm(false);
            setActiveTab("WILL_UPDATE");
            window.requestAnimationFrame(() => document.getElementById("filing-review-table")?.scrollIntoView({ behavior: "smooth", block: "start" }));
          }}
        />
      ) : null}

      {showBringForwardConfirm && filing && ftwReview ? (
        <BringForwardConfirmationModal
          busy={ftwBusy}
          clientName={filing.dashboard_client_name || "Not provided"}
          planName={filing.dashboard_plan_name || ftwReview.plan_lookup?.plan_name || "Not provided"}
          planNumber={filing.dashboard_plan_number || "Not provided"}
          targetYear={ftwReview.year || "Not provided"}
          onClose={() => setShowBringForwardConfirm(false)}
          onConfirm={() => void confirmAutomatedBringForward()}
        />
      ) : null}

      {activeWorkflowStep ? (
        <WorkflowDetailDialog
          actionRequiredCount={actionRequiredCount}
          busy={reviewInteractionBusy}
          auditPdfBusy={auditPdfBusy}
          filing={filing}
          foundCount={foundCount}
          ftwCurrentLoaded={ftwCurrentLoaded}
          ftwReadyToSend={ftwReadyToSend}
          onClose={() => setActiveWorkflowStep(null)}
          onOpenBringForward={openFtwBringForward}
          onQuery={() => prepareFtw(true)}
          onViewAuditPDF={viewFtwAuditPdf}
          onSelectSchedule={selectFtwScheduleMatch}
          onShowTab={(tab) => {
            setActiveTab(tab);
            setActiveWorkflowStep(null);
            window.requestAnimationFrame(() => document.getElementById("filing-review-table")?.scrollIntoView({ behavior: "smooth", block: "start" }));
          }}
          scheduleCandidates={scheduleCandidates}
          step={activeWorkflowStep}
          totalFields={totalFields}
          willUpdateCount={sendableUpdateRows.length}
        />
      ) : null}

      {showTechnicalDrawer ? (
        <TechnicalReviewDrawer
          busy={reviewInteractionBusy}
          canSendUpdate={ftwReadyToSend}
          filing={filing}
          onClose={() => setShowTechnicalDrawer(false)}
          onPreparePreview={() => prepareFtw(false)}
          onPreviewXml={rebuildXml}
          onQueryCurrent={() => prepareFtw(true)}
          onReEvaluate={reEvaluateWithLatestRules}
          onRetryExtraction={retryFailedExtraction}
          onSaveManualMatch={saveFtwManualMatch}
          onSelectScheduleMatch={selectFtwScheduleMatch}
          onSendUpdate={requestFtwSend}
          sendBusy={ftwSendBusy}
        />
      ) : null}
    </div>
  );
}

function ScheduleAGroupOverview({ filing, busy, onRefresh, toast }: {
  filing: FilingDetail; busy: boolean; onRefresh: () => void; toast: ReactNode;
}) {
  const groups = filing.schedule_a_groups || [];
  const status = (group: typeof groups[number]) => {
    if (!group.ready) return "Preparing";
    if (group.automation_status === "COMPLETED") return "Completed";
    if (group.automation_status === "SAFE_TO_SEND") return "Ready";
    if (group.automation_status === "DISABLED") return "Automation restricted";
    if (group.decision_required_count || group.automation_status === "ACTION_NEEDED") return "Needs attention";
    return "Checking";
  };
  return <main className="review-page approval-workspace-page">
    {toast}
    <section className="card card-pad">
      <h1>{formatFilingDisplayName(filing.file_name)}</h1>
      <p>This upload contains separate Schedule As. Each schedule has its own values, broker payments and update status. Eligible schedules can proceed while others await review.</p>
      {filing.automation_validation_run_id ? <p role="status">Validation only — FT Williams updates are disabled.</p> : null}
      <button type="button" className="button secondary" disabled={busy} onClick={onRefresh}>
        {busy ? <InlineLoader label="Refreshing schedules" /> : <><RefreshCw size={16} /> Refresh FTW Data</>}
      </button>
    </section>
    <section className="card card-pad">
      <h2>Schedule As in this upload</h2>
      {!groups.length ? <p role="status">Schedule As are being prepared. Refresh to check their progress.</p> : null}
      {groups.map((group) => <article className="card card-pad" key={group.filing_id}>
        <h3>{group.label}</h3>
        <p>Original pages {group.pages.join(", ")}{group.contract_number ? ` · Contract ${group.contract_number}` : ""}</p>
        <p><strong>{status(group)}</strong> · {group.decision_required_count} decision{group.decision_required_count === 1 ? "" : "s"}</p>
        {group.automation_reasons.map((reason, index) => <p key={index}>{reason}</p>)}
        <Link className="button secondary" to={`/filings/${group.filing_id}`}>Open Schedule A</Link>
      </article>)}
    </section>
  </main>;
}

function ReviewStat({ icon, label, value, detail, tone }: { icon: ReactNode; label: string; value: string | number; detail: string; tone?: "ready" | "danger" | "warn" | "info" }) {
  return (
    <div className={`review-stat ${tone ? `review-stat-${tone}` : ""}`}>
      <span className="review-stat-icon">{icon}</span>
      <div>
        <span>{label}</span>
        <strong>{value}</strong>
        <small>{detail}</small>
      </div>
    </div>
  );
}

function ReviewToastMessage({ onClose, toast }: { onClose: () => void; toast: NonNullable<ReviewToast> }) {
  const Icon = toast.tone === "success" ? CheckCircle2 : toast.tone === "info" ? RefreshCw : AlertTriangle;
  return (
    <div className={`review-toast toast-${toast.tone}`} role="status" aria-live="polite">
      <Icon size={18} />
      <span>
        <strong>{toast.title}</strong>
        <small>{toast.message}</small>
        {toast.reason ? (
          <details className="review-toast-details">
            <summary>View technical details</summary>
            <small className="review-toast-detail"><b>Reason:</b> {toast.reason}</small>
          </details>
        ) : null}
        {toast.nextAction ? <small className="review-toast-detail"><b>Next step:</b> {toast.nextAction}</small> : null}
        {toast.code ? <small className="review-toast-code">Reference: {toast.code}</small> : null}
      </span>
      <button type="button" onClick={onClose} aria-label="Dismiss notification">
        <X size={15} />
      </button>
    </div>
  );
}

function automationNeedsNoOperatorAction(filing: FilingDetail, currentDecisionCount = 0) {
  const status = filing.automation_status || "DISABLED";
  if (status === "COMPLETED") return true;
  if (filing.automation_validation_run_id || currentDecisionCount > 0) return false;
  return status === "PROCESSING"
    || (status === "BRING_FORWARD_REQUIRED" && filing.automation_next_action === "AUTOMATE_BRING_FORWARD")
    || (status === "SAFE_TO_SEND" && filing.automation_next_action === "AUTO_SEND");
}

function automationRequiresOperatorAction(filing: FilingDetail, currentDecisionCount: number) {
  if (filing.automation_status === "FAILED") return true;
  if (filing.automation_status !== "ACTION_NEEDED") return false;
  return filing.automation_next_action !== "RESOLVE_ISSUES" || currentDecisionCount > 0;
}

function AutomationExceptionActions({
  busy,
  nextAction,
  onConfirmBringForward,
  onOpenBringForward,
  onOpenTechnical,
  onResolve,
  onRetry,
}: {
  busy: boolean;
  nextAction?: string | null;
  onConfirmBringForward: () => void;
  onOpenBringForward: () => void;
  onOpenTechnical: () => void;
  onResolve: () => void;
  onRetry: () => void;
}) {
  if (nextAction === "CONFIRM_BRING_FORWARD") {
    return <button className="button" type="button" disabled={busy} onClick={onConfirmBringForward}><ShieldCheck size={16} /> Confirm Bring Forward</button>;
  }
  if (nextAction === "MAP_FTW_BROWSER_PLAN") {
    return <button className="button" type="button" disabled={busy} onClick={onOpenTechnical}><ShieldCheck size={16} /> Confirm FTW plan</button>;
  }
  if (nextAction === "LOGIN_TO_FTW") {
    return (
      <>
        <button className="button" type="button" disabled={busy} onClick={onRetry}><RefreshCw size={16} /> Retry automation</button>
        <button className="button secondary" type="button" disabled={busy} onClick={onOpenBringForward}><ExternalLink size={16} /> Open FTW</button>
      </>
    );
  }
  if (nextAction === "START_LOCAL_AGENT") {
    return (
      <>
        <button className="button" type="button" disabled={busy} onClick={onRetry}><RefreshCw size={16} /> Check local agent</button>
        <button className="button secondary" type="button" disabled={busy} onClick={onOpenBringForward}><ExternalLink size={16} /> Manual Bring Forward</button>
      </>
    );
  }
  if (nextAction === "MANUAL_BRING_FORWARD") {
    return <button className="button" type="button" disabled={busy} onClick={onOpenBringForward}><ExternalLink size={16} /> Open FTW Bring Forward</button>;
  }
  if (nextAction === "MANUAL_SCHEDULE_A_UPDATE") {
    return <button className="button" type="button" disabled={busy} onClick={onResolve}><AlertTriangle size={16} /> Review Schedule A</button>;
  }
  if (nextAction === "RETRY" || nextAction === "RETRY_AFTER_CURRENT_QUERY") {
    return <button className="button" type="button" disabled={busy} onClick={onRetry}><RefreshCw size={16} /> Retry</button>;
  }
  return <button className="button" type="button" disabled={busy} onClick={onResolve}><AlertTriangle size={16} /> Resolve & Continue</button>;
}

function AutomationWorkflowNotice({
  decisionLabels,
  filing,
  localAgentStatus,
  onReview,
}: {
  decisionLabels: string[];
  filing: FilingDetail;
  localAgentStatus: FTWLocalAgentStatus | null;
  onReview: () => void;
}) {
  const status = ["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing.processing_summary?.extraction_status || "") ? "PROCESSING" : filing.automation_status;
  if (filing.automation_validation_run_id) {
    return <section className="automation-workflow-notice info" aria-live="polite">
      <div className="automation-workflow-state"><span className="badge info">Validation only</span>
        <div className="automation-workflow-copy"><strong>Checking automatic processing</strong>
          <p>FT Williams updates are suppressed for this validation run. {decisionLabels.length ? `${decisionLabels.length} items still need attention.` : "No field decisions remain."}</p>
        </div>
      </div>
      {decisionLabels.length > 0 && <button className="button" type="button" onClick={onReview}>Review remaining issues</button>}
    </section>;
  }
  if (!status || status === "DISABLED") return null;
  const waitingForManualSend = status === "SAFE_TO_SEND"
    && filing.automation_next_action === "MANUAL_SEND";
  const presentation = status === "COMPLETED"
    ? { label: "Completed", title: isVerifiedNoChange(filing) ? "No changes needed" : "FT Williams update verified", tone: "ready" }
    : waitingForManualSend
      ? {
          label: "Ready",
          title: "Ready to update FT Williams",
          tone: "ready",
        }
    : status === "ACTION_NEEDED"
      ? { label: "Action Needed", title: "One or more items need your decision", tone: "warn" }
      : status === "FAILED"
        ? { label: "Failed", title: "Automation stopped safely", tone: "fail" }
        : { label: "Processing", title: "ERISAPros is handling this filing", tone: "info" };
  const reasons = filing.automation_reasons?.filter(Boolean) || [];
  const showReasonList = status === "ACTION_NEEDED" || status === "FAILED";
  const compactReasons = decisionLabels.length ? decisionLabels : uniqueAutomationReasonLabels(reasons);
  const decisionCount = compactReasons.length;
  return (
    <section className={`automation-workflow-notice ${presentation.tone}`} aria-live="polite">
      <div className="automation-workflow-state">
        <span className={`badge ${presentation.tone}`}>{presentation.label}</span>
        <div className="automation-workflow-copy">
          <strong>{status === "ACTION_NEEDED" && decisionCount
            ? `${decisionCount} decision${decisionCount === 1 ? " needs" : "s need"} your attention`
            : presentation.title}</strong>
          <p>
            {waitingForManualSend
              ? "All checks are complete. Review the changes below, then send them to FT Williams."
              : showReasonList
              ? "Automation paused safely. Review the pending decisions below to continue."
              : isVerifiedNoChange(filing) ? "Verified values already match FT Williams. No update was sent."
              : reasons[0] || "No manual action is required while the automated workflow is running."}
          </p>
        </div>
      </div>
      <div className="automation-workflow-controls">
        {showReasonList && compactReasons.length ? (
          <div className="automation-decision-summary">
            <button className="button automation-review-fields" type="button" onClick={onReview}>
              <ListChecks size={16} /> Review decisions
            </button>
            <details>
              <summary>View decisions needing attention <span>{decisionCount}</span><ChevronDown size={15} /></summary>
              <ul className="automation-reason-list">
                {compactReasons.map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
            </details>
          </div>
        ) : null}
        {localAgentStatus?.enabled ? (
          <span className={`local-agent-status ${localAgentStatus.connected ? "connected" : "attention"}`}>
            <i aria-hidden="true" />
            Local FT Williams agent: {localAgentStatusLabel(localAgentStatus)}
          </span>
        ) : null}
      </div>
    </section>
  );
}

function localAgentStatusLabel(status: FTWLocalAgentStatus) {
  if (status.connected) return "Connected";
  if (status.status === "LOGIN_REQUIRED") return "Login required";
  if (status.status === "PAUSED") return "Paused";
  if (status.status === "PAUSING") return "Pausing";
  if (status.status === "RESUMING") return "Resuming";
  if (status.status === "WAITING") return "Waiting for account";
  return "Offline";
}

function uniqueAutomationReasonLabels(reasons: string[]) {
  const labels = reasons.map((reason) => reason
    .replace(/\s+confidence\s+\d+%.*$/i, "")
    .replace(/\s+requires review\.?$/i, "")
    .replace(/\s+has no source evidence\.?$/i, "")
    .trim());
  return labels.filter((label, index) => Boolean(label) && labels.indexOf(label) === index);
}

function AutomationSimpleSummary({
  filing,
  foundCount,
  onOpenAdvancedReview,
  totalFields,
  willUpdateCount,
}: {
  filing: FilingDetail;
  foundCount: number;
  onOpenAdvancedReview: () => void;
  totalFields: number;
  willUpdateCount: number;
}) {
  const completed = filing.automation_status === "COMPLETED";
  const broughtForward = Boolean(filing.automation_bring_forward_submitted_at);
  return (
    <section className={`automation-simple-summary ${completed ? "complete" : "processing"}`}>
      <div className="automation-simple-icon">{completed ? <CheckCircle2 size={28} /> : <Sparkles size={28} />}</div>
      <div className="automation-simple-copy">
        <span>{completed ? "Verified result" : "Straight-through processing"}</span>
        <h2>{completed ? "This filing is complete" : "No review is required right now"}</h2>
        <p>
          {completed
            ? isVerifiedNoChange(filing)
              ? "Verified source values already match FT Williams. No update was sent. The detailed comparison remains available for audit purposes."
              : "ERISAPros verified the saved FT Williams values. The detailed comparison remains available for audit purposes."
            : "ERISAPros is matching, validating, sending, and verifying this filing automatically. You can leave this page."}
        </p>
      </div>
      <dl className="automation-simple-metrics">
        <div><dt>Fields found</dt><dd>{foundCount} / {totalFields || 61}</dd></div>
        <div><dt>FTW changes</dt><dd>{willUpdateCount}</dd></div>
        <div><dt>Bring Forward</dt><dd>{broughtForward ? "Used" : "Not needed"}</dd></div>
      </dl>
      <button className="button secondary automation-advanced-button" type="button" onClick={onOpenAdvancedReview}>
        <Eye size={16} /> Open Advanced Review
      </button>
    </section>
  );
}

function isVerifiedNoChange(filing: FilingDetail | null | undefined) {
  return Boolean(filing?.automation_status === "COMPLETED"
    && filing.verified_update_action === "NO_CHANGE" && filing.verified_update_count === 0
    && !filing.ftw_review?.broker_updates_pending);
}

function hasPendingBrokerUpdate(review: FTWilliamsReview | null | undefined, brokerDecisionCount: number) {
  const roster = review?.schedule_a_broker_roster;
  return Boolean(review?.broker_updates_pending && !brokerDecisionCount && roster && (roster.mode === "REPLACE" || roster.write_strategy === "MERGE")
    && (["VERIFIED", "VERIFIED_EMPTY"].includes(roster.state) || roster.write_strategy === "MERGE") && roster.destination_ready !== false);
}

function PendingBrokerUpdateSummary({review, rows}: {review: FTWilliamsReview; rows: ScheduleABrokerRow[]}) {
  const roster = review.schedule_a_broker_roster!;
  const automatic = roster.write_strategy === "MERGE";
  const paidRows = rows.filter(row => [row.commission_total, row.fee_total]
    .some(value => Number(String(value || "0").replace(/[$,\s]/g, "")) !== 0));
  return <section className="schedule-a-broker-panel card" id="schedule-a-broker-rows" aria-label="Pending verified broker update">
    <h3>{automatic ? "Automatic broker update" : "Verified broker update"}</h3>
    <p>{automatic ? "Usable extracted recipients update automatically; unmentioned existing brokers are preserved." : `Existing brokers: ${roster.existing_count}. Verified replacement: ${roster.replacement_count}.`} This counts as one broker-list update. Normal filing and FT Williams write checks still apply.</p>
    {review.ftw_editable !== true ? <p role="status">FT Williams has not confirmed this filing is editable. The verified broker changes cannot be sent yet.</p> : null}
    {paidRows.length ? <div className="schedule-a-broker-table-wrap"><table className="schedule-a-broker-table">
      <thead><tr><th>Broker / person</th><th>Address</th><th>Commission</th><th>Fees</th></tr></thead>
      <tbody>{paidRows.map((row,index) => <tr key={index}><td>{row.name}</td>
        <td>{[row.address_line_1,row.address_line_2,row.city,row.state,row.zip_code].filter(Boolean).join(", ")}</td>
        <td>{row.commission_total ?? "Unconfirmed"}</td><td>{row.fee_total ?? "Unconfirmed"}</td></tr>)}</tbody>
    </table></div> : <p>No brokers in the verified replacement list.</p>}
    <p>Use All Fields to inspect the complete broker list.</p>
  </section>;
}

function isVerifiedFTWilliamsUpdate(review: FTWilliamsReview | null | undefined) {
  return review?.status === "UPDATE_SENT" && review.update_progress !== "PARTIAL"
    && !review.broker_updates_pending && isVerifiedFTWilliamsSubmission(review);
}

function isVerifiedFTWilliamsSubmission(review: FTWilliamsReview | null | undefined) {
  const receipt = review?.update_receipt;
  const refreshedVerifiedReceipt = Boolean(
    review?.status === "CURRENT_QUERIED"
    && review.current_query_success && review.current_query_complete === true
    && receipt?.receipt_id && receipt.year && receipt.year === review.year
    && (review.update_confirmed_count || 0) >= (review.update_attempted_count || 0)
    && (!receipt.action.includes("SCHEDULE_A")
      || Boolean(receipt.ftw_seq_no && String(receipt.ftw_seq_no) === String(review.ftw_seq_no))),
  );
  return Boolean(
    review
    && !review.active_failure
    && (review.status === "UPDATE_SENT" || refreshedVerifiedReceipt)
    && review.update_verification_attempted
    && review.update_verification_success === true
    && ((review.update_attempted_count || 0) > 0 || review.broker_update_verified === true)
    && (review.update_remaining_count || 0) === 0
  );
}

function timedOutFtwResultToast(filing: FilingDetail | null, pending: TimedOutFtwRequest | null): ReviewToast {
  if (!pending || filing?.id !== pending.filingId) return null;
  const review = filing.ftw_review;
  const receipt = review?.update_receipt;
  if (!receipt?.receipt_id || receipt.receipt_id === pending.previousReceiptId
      || review?.active_failure || !isVerifiedFTWilliamsSubmission(review)) return null;
  const complete = isVerifiedFTWilliamsUpdate(review);
  const confirmed = review?.update_confirmed_count || 0;
  return {
    tone: "success",
    title: complete ? "FT Williams update verified" : "Selected updates verified",
    message: `${confirmed ? `${confirmed} field${confirmed === 1 ? "" : "s"}` : "Broker changes"} verified by FT Williams after the gateway timed out.${complete ? "" : " The filing remains incomplete; unresolved items still need attention."}`,
    sticky: true,
  };
}

function FTWUpdateSuccessNotice({
  auditPdfBusy,
  onViewAuditPDF,
  review,
  reviewNoteCount,
}: {
  auditPdfBusy: boolean;
  onViewAuditPDF: () => void;
  review: FTWilliamsReview;
  reviewNoteCount: number;
}) {
  if (!isVerifiedFTWilliamsUpdate(review)) return null;
  const confirmed = review.update_confirmed_count || review.update_attempted_count || 0;
  const receipt = review.update_receipt;
  const planUrl = receipt?.ftw_plan_url || ftwPlanPageUrl(review);
  const destination = [
    receipt?.year ? `Plan year ${receipt.year}` : null,
    receipt?.ftw_seq_no ? `Schedule A #${receipt.ftw_seq_no}` : null,
    receipt?.carrier_name || receipt?.schedule_desc || null,
    receipt?.contract_number ? `Contract ${receipt.contract_number}` : null,
  ].filter(Boolean).join(" · ");
  const verifiedAt = receipt?.verified_at
    ? new Date(receipt.verified_at).toLocaleString()
    : review.updated_at
      ? new Date(review.updated_at).toLocaleString()
      : null;
  return (
    <section className="ftw-verification-summary complete ftw-update-success-notice" role="status" aria-live="polite">
      <div className="ftw-verification-icon"><CheckCircle2 size={22} /></div>
      <div className="ftw-verification-copy">
        <span>Verified by FT Williams</span>
        <strong>{ftwReceiptActionLabel(receipt?.action)}</strong>
        <small>
          {confirmed === 0 && review.broker_update_verified
            ? "FT Williams returned and verified the saved broker list."
            : `FT Williams returned the saved values for ${confirmed} field${confirmed === 1 ? "" : "s"}.`}
          {reviewNoteCount ? ` ${reviewNoteCount} extraction note${reviewNoteCount === 1 ? " is" : "s are"} retained for audit; no action is required.` : " No further update action is required."}
        </small>
        {destination ? <small className="ftw-update-receipt-destination">{destination}</small> : null}
        {verifiedAt ? <small className="ftw-update-receipt-time">Read-back verified {verifiedAt}</small> : null}
      </div>
      <dl className="ftw-update-receipt-metrics" aria-label="Automatic filing decision summary">
        <div><dt>Updated</dt><dd>{review.will_update_count || confirmed}</dd></div>
        <div><dt>Kept current</dt><dd>{review.kept_current_count || 0}</dd></div>
        <div><dt>Skipped</dt><dd>{review.skipped_empty_count || 0}</dd></div>
        <div><dt>Decisions needed</dt><dd>{review.decision_required_count || 0}</dd></div>
      </dl>
      <div className="ftw-update-receipt-actions" aria-label="FT Williams update evidence actions">
        {planUrl ? (
          <a className="button secondary" href={planUrl} target="_blank" rel="noreferrer">
            <ExternalLink size={15} /> Open in FT Williams
          </a>
        ) : null}
        {review.audit_pdf_status === "AVAILABLE" ? (
          <button className="button secondary" type="button" disabled={auditPdfBusy} aria-busy={auditPdfBusy} onClick={onViewAuditPDF}>
            {auditPdfBusy ? <InlineLoader label="Preparing verified PDF" /> : <><FileText size={15} /> View verified PDF</>}
          </button>
        ) : null}
      </div>
      {(review.update_results || []).length ? (
        <details className="ftw-update-receipt-details">
          <summary>View {review.update_results?.length || 0} verified field result{review.update_results?.length === 1 ? "" : "s"}</summary>
          <div className="ftw-update-receipt-table-wrap">
            <table>
              <thead><tr><th>Field</th><th>Sent</th><th>FT Williams returned</th><th>Status</th></tr></thead>
              <tbody>
                {(review.update_results || []).map((result, index) => (
                  <tr key={result.field_id || result.tag || index}>
                    <th scope="row">{result.label}</th>
                    <td>{result.sent_value || "Blank"}</td>
                    <td>{result.returned_value == null ? "Not returned" : result.returned_value || "Blank"}</td>
                    <td><span className={result.status === "VERIFIED" ? "receipt-status-verified" : "receipt-status-attention"}>{result.status === "VERIFIED" ? "Verified" : "Needs attention"}</span><SentExtractionWarning result={result} review={review} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </section>
  );
}

function ftwReceiptActionLabel(action: FTWilliamsUpdateReceipt["action"] | undefined) {
  switch (action) {
    case "SCHEDULE_A_CREATED": return "New Schedule A created";
    case "SCHEDULE_A_UPDATED": return "Existing Schedule A updated";
    case "FORM_5500_UPDATED_AND_SCHEDULE_A_CREATED": return "Form 5500 updated · New Schedule A created";
    case "FORM_5500_AND_SCHEDULE_A_UPDATED": return "Form 5500 and Existing Schedule A updated";
    case "FORM_5500_UPDATED": return "Form 5500 updated";
    default: return "Data updated and verified successfully";
  }
}

function reviewChangeToast(previous: FilingDetail | null, next: FilingDetail): ReviewToast {
  if (!previous) return null;
  if (reviewChangeSignature(previous) === reviewChangeSignature(next)) return null;
  const displayName = formatFilingDisplayName(next.file_name);
  if (!previous.ftw_review?.current_query_success && next.ftw_review?.current_query_success) {
    return {
      tone: "success",
      title: "FT Williams data loaded",
      message: `Current Form 5500 and Schedule A values are ready for ${displayName}.`,
    };
  }
  if (previous.status !== next.status) {
    if (next.status === "QUERYING_FTW_CURRENT" || next.status === "EXTRACTED" || next.status === "MAPPED") {
      return {
        tone: "success",
        title: "Loading FT Williams current data",
        message: "ERISAPros is fetching current values for comparison.",
      };
    }
    if (next.status === "NEEDS_REVIEW" || next.status === "READY_FOR_APPROVAL") {
      return {
        tone: "success",
        title: "Review is ready",
        message: `${displayName} is ready for field decisions.`,
      };
    }
    if (next.status === "APPROVED") {
      return {
        tone: "success",
        title: "Ready to select updates",
        message: `${displayName} is ready for selected FT Williams changes.`,
      };
    }
    if (next.status === "FAILED" || next.status === "REJECTED") {
      return {
        tone: "error",
        title: "Filing needs attention",
        message: `${displayName} needs review before it can continue.`,
      };
    }
  }
  return null;
}

function reviewChangeSignature(filing: FilingDetail) {
  return [
    filing.status,
    filing.updated_at,
    (filing.fields || []).length,
    filing.missing_high_priority_count,
    filing.missing_medium_priority_count,
    filing.missing_low_priority_count,
    filing.low_confidence_count,
    filing.unmapped_count,
    filing.ftw_review?.status || "",
    filing.ftw_review?.current_query_success ? "ftw-loaded" : "ftw-pending",
    filing.ftw_review?.updated_at || "",
  ].join("|");
}

type FTWFormKind = "FORM_5500" | "SCHEDULE_A";

function expectsCurrentForForm(fields: ExtractedField[], reviewRows: ReviewDecisionRow[], formType: FTWFormKind) {
  const formLabelValue = formType === "FORM_5500" ? "Form 5500" : "Schedule A";
  return fields.some((field) => field.form_type === formType) || reviewRows.some((row) => row.formLabel === formLabelValue);
}

function hasLoadedCurrentForForm(review: FTWilliamsReview | null, formType: FTWFormKind) {
  if (!review?.current_query_success) return false;
  return (review.fields || []).some((field) => {
    if (field.form_type !== formType) return false;
    return hasUsableFtwCurrentValue(field.current_value);
  });
}

function hasUsableFtwCurrentValue(value: string | null | undefined) {
  const text = String(value || "").trim().toLowerCase();
  return Boolean(text && text !== "no current value" && text !== "not found" && text !== "pending");
}

function ftwPlanPageUrl(review: FTWilliamsReview | null) {
  const providedUrl = String(review?.ftw_plan_url || "").trim();
  if (providedUrl) return providedUrl;
  const customerId = String(review?.ftw_browser_customer_id || "").trim();
  const planId = String(review?.ftw_browser_plan_id || "").trim();
  const year = String(review?.year || review?.comparison_year || "").trim();
  if (!customerId || !planId || !year) return "";
  const plan = `${encodeURIComponent(customerId)},${encodeURIComponent(planId)}`;
  return `https://ftwilliam.com/cgi-bin/index.cgi?#go=iframe&page=/cgi-bin/PlanDoc2.cgi&PerformDoc5500=1&plan=${plan}&Year=${encodeURIComponent(year)}`;
}

function resolvedFtwQueryState(review: FTWilliamsReview | null): NonNullable<FTWilliamsReview["query_state"]> {
  if (!review) return "NOT_QUERIED";
  if (review.query_state === "PLAN_MATCH_REQUIRED") return "PLAN_MATCH_REQUIRED";
  if (review.query_state === "QUERY_FAILED") return "QUERY_FAILED";
  if (review.query_state === "FORM_5500_MISSING") return "FORM_5500_MISSING";
  if (review.query_state === "SCHEDULE_A_MISSING" || review.bring_forward_required) return "SCHEDULE_A_MISSING";
  if (review.query_state === "MATCHED" || review.current_query_success) return "MATCHED";
  if (!review.current_query_sent) return "NOT_QUERIED";
  if (["MISSING_IDENTIFIERS", "FOUND_NO_FTW_IDS", "MULTIPLE_MATCHES", "NOT_FOUND"].includes(review.plan_lookup?.status || "")) {
    return "PLAN_MATCH_REQUIRED";
  }
  return "QUERY_FAILED";
}

function ftwQueryStatusContent(review: FTWilliamsReview | null) {
  if (!review) return null;
  const state = resolvedFtwQueryState(review);
  const clientError = review.client_error;
  const reason = review.plan_lookup?.error_message
    || clientError?.reason
    || clientError?.message
    || review.error_message
    || undefined;
  if (state === "PLAN_MATCH_REQUIRED") {
    const matchStatus = review.plan_lookup?.status;
    const multipleMatches = matchStatus === "MULTIPLE_MATCHES";
    let message = "Confirm the client and plan in FT Williams, then select the correct plan for this filing.";
    if (multipleMatches) {
      message = "Multiple possible plans were found. Select the correct plan to continue.";
    } else if (matchStatus === "NOT_FOUND") {
      message = "The lookup did not find a plan the current FT Williams connection could verify. Check access and the plan identifiers.";
    } else if (matchStatus === "MISSING_IDENTIFIERS") {
      message = "Check the sponsor EIN and plan number in the source documents.";
    } else if (matchStatus === "FOUND_NO_FTW_IDS") {
      message = "The lookup found a plan without the identifiers needed to load its filing. Ask the filing owner to verify the plan.";
    }
    return {
      state,
      tone: "error" as const,
      title: multipleMatches ? "Choose the correct FT Williams plan" : "FT Williams plan needs confirmation",
      message,
      reason,
      nextAction: "This selection applies to this filing.",
    };
  }
  if (state === "QUERY_FAILED") {
    return {
      state,
      tone: "error" as const,
      title: "FT Williams current-data query failed",
      message: reason || "FT Williams did not return usable current filing data.",
      reason,
      nextAction: clientError?.next_action || "Check the FT Williams connection and retry the query.",
    };
  }
  if (state === "FORM_5500_MISSING" || state === "SCHEDULE_A_MISSING") {
    const record = state === "FORM_5500_MISSING" ? "Form 5500" : "Schedule A";
    return {
      state,
      tone: "warning" as const,
      title: `Current-year ${record} is missing`,
      message: `The FT Williams plan was found. FT Williams reports no ${record} for the selected year.`,
      reason,
      nextAction: "Open FTW Bring Forward, complete it there, then return to refresh this filing.",
    };
  }
  return null;
}

function sendValidationNoticeFromError(
  message: string,
  rows: ReviewDecisionRow[],
): NonNullable<SendValidationNotice> | null {
  if (!/FT Williams field validation issue|organization code.*required|pre-send validation failed/i.test(message)) {
    return null;
  }
  const normalizedMessage = message.toLowerCase();
  const matchedField = rows.find((row) => row.fieldId && normalizedMessage.includes(row.label.toLowerCase()));
  const countMatch = message.match(/(\d+) FT Williams field validation issue/i);
  return {
    fieldId: matchedField?.fieldId,
    fieldLabel: matchedField?.label,
    issueCount: Number(countMatch?.[1] || 1),
    message,
  };
}

function sendLockReason(
  filing: FilingDetail | null,
  form5500SafetyReady: boolean,
  scheduleASafetyReady: boolean,
  ftwCurrentLoaded: boolean,
) {
  const retryingFailedFtwUpdate = filing?.status === "FAILED" && filing.ftw_review?.status === "UPDATE_FAILED";
  if (filing?.ftw_review?.ftw_editable === false) return "Filing is locked in FT Williams";
  if (!ftwCurrentLoaded) return "Query FTW current data first";
  if (!form5500SafetyReady) return "Form 5500 current data missing";
  if (!scheduleASafetyReady) return "Schedule A match or current data missing";
  return "Requires safe FTW current query";
}

function WorkflowStepper({
  filing,
  ftwReadyToSend,
  needsDecisionCount,
  onStepSelect,
}: {
  filing: FilingDetail;
  ftwReadyToSend: boolean;
  needsDecisionCount: number;
  onStepSelect: (step: WorkflowStepKey) => void;
}) {
  const reprocessing = Boolean(filing.processing_summary?.is_reprocessing && ["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing.processing_summary.extraction_status || ""));
  const processing = reprocessing || (isProcessingStatus(filing.status ?? "UPLOADED") && !(filing.fields || []).length);
  const ftwQuerying = filing.status === "QUERYING_FTW_CURRENT";
  const ftwLoaded = Boolean(filing.ftw_review?.current_query_success);
  const ftwScheduleMatch = Boolean(filing.ftw_review?.schedule_a_match);
  const ftwScheduleIsNew = Boolean(filing.ftw_review?.schedule_a_match?.create_new);
  const ftwScheduleNeedsDecision = Boolean(
    ftwLoaded
    && !filing.ftw_review?.schedule_a_match
    && ((filing.ftw_review?.schedule_a_candidates || []).length || filing.ftw_review?.bring_forward_required),
  );
  const ftwScheduleStatus = ftwScheduleIsNew ? "New Schedule A prepared" : ftwScheduleMatch ? "Best match selected" : ftwScheduleNeedsDecision ? "Needs your decision" : null;
  const updateSent = !processing && isVerifiedFTWilliamsUpdate(filing.ftw_review);
  const ftwUpdateStep = ftwWorkflowStep({
    automationCompleted: filing.automation_status === "COMPLETED",
    currentQuerySucceeded: ftwLoaded,
    needsDecisionCount,
    verifiedUpdate: updateSent,
  });
  const steps = [
    { key: "INTAKE" as const, label: "Intake", detail: "Package received", state: "done" },
    { key: "EXTRACTION" as const, label: "Extraction", detail: reprocessing ? "Reprocessing stored source" : filing.extraction_provider || "Waiting", state: reprocessing ? "active" : (filing.fields || []).length ? "done" : processing ? "active" : "pending" },
    { key: "FTW_LOADED" as const, label: "FTW loaded", detail: ftwLoaded ? "Current values loaded" : ftwQuerying ? "Fetching current values" : "Query current values", state: ftwScheduleNeedsDecision ? "active" : ftwLoaded ? "done" : ftwQuerying ? "active" : "pending" },
    { key: "REVIEW" as const, label: "Review", detail: updateSent ? "Verified update complete" : processing ? "Waiting for extraction" : needsDecisionCount ? `${needsDecisionCount} fields need decision` : "No blockers", state: updateSent ? "done" : processing ? "pending" : needsDecisionCount ? "active" : "done" },
    { key: "FTW_UPDATE" as const, label: "FTW update", ...ftwUpdateStep, ...(reprocessing ? {state:"pending",detail:"Waiting for fresh extraction"} : {}) },
  ];
  return (
    <section className="approval-progress-card">
      <div className="approval-workflow-source">
        <span><FileText size={14} /> Share File</span>
        <i aria-hidden="true">⇄</i>
        <strong>FTW Comparison</strong>
      </div>
      <div className="approval-stepper">
        {steps.map((step, index) => (
          <button className={`approval-step step-${step.state}`} key={step.label} type="button" onClick={() => onStepSelect(step.key)}>
            <span className="approval-step-index">
              {step.state === "done" ? <Check size={16} /> : step.state === "locked" ? <Lock size={16} /> : index + 1}
            </span>
            <div>
              <strong>{step.label}</strong>
              <small>{step.key === "FTW_LOADED" && ftwScheduleStatus ? ftwScheduleStatus : step.state === "done" ? "Complete" : step.state === "active" ? (step.key === "EXTRACTION" && reprocessing ? "Processing" : "Needs review") : step.state === "locked" ? "Locked" : "Pending"}</small>
              <em>{step.detail}</em>
            </div>
            {index < steps.length - 1 ? <i /> : null}
          </button>
        ))}
      </div>
    </section>
  );
}

function FTWQueryStatusBanner({
  busy,
  onOpenBringForward,
  onReconcile,
  onRetry,
  onSelectPlan,
  review,
  staleOperation,
}: {
  busy: boolean;
  onOpenBringForward: () => void;
  onReconcile: (resolution: "VERIFY_CURRENT" | "RESET_FAILED") => void;
  onRetry: () => void;
  onSelectPlan: () => void;
  review: FTWilliamsReview | null;
  staleOperation: boolean;
}) {
  const content = ftwQueryStatusContent(review);
  if (!content) return null;
  const bringForward = content.state === "FORM_5500_MISSING" || content.state === "SCHEDULE_A_MISSING";
  const planMatchRequired = content.state === "PLAN_MATCH_REQUIRED";
  return (
    <section className={`filing-guidance guidance-${content.tone}`} role="alert" aria-label="FT Williams query status">
      <div className="filing-guidance-icon"><AlertTriangle size={21} /></div>
      <div className="filing-guidance-copy">
        <span className="filing-guidance-source">FT Williams status</span>
        <strong>{content.title}</strong>
        <p>{content.message}</p>
        <small>{content.nextAction}</small>
        {content.reason ? (
          <details className="filing-guidance-details">
            <summary>View technical details</summary>
            <p>{content.reason}</p>
          </details>
        ) : null}
        {review?.updated_at ? <small className="filing-guidance-timestamp">Last checked: {formatDate(review.updated_at)}</small> : null}
      </div>
      <div className="filing-guidance-actions">
        {staleOperation ? (
          <>
            <button className="button secondary" type="button" disabled={busy} onClick={() => onReconcile("VERIFY_CURRENT")}>
              <RefreshCw size={15} /> Verify current FTW state
            </button>
            <button className="button button-warn" type="button" disabled={busy} onClick={() => onReconcile("RESET_FAILED")}>
              <ShieldCheck size={15} /> Allow retry
            </button>
          </>
        ) : null}
        {planMatchRequired ? (
          <button className="button" type="button" disabled={busy} onClick={onSelectPlan}>
            <Search size={15} /> Select plan
          </button>
        ) : (
          <button className={`button ${bringForward ? "button-warn" : "secondary"}`} type="button" disabled={busy} onClick={bringForward ? onOpenBringForward : onRetry}>
            {bringForward ? <><ExternalLink size={15} /> Open FTW Bring Forward</> : <><RefreshCw size={15} /> Retry FTW query</>}
          </button>
        )}
      </div>
    </section>
  );
}

function FilingGuidancePanel({
  actionRequiredCount,
  actions,
  bringForwardRequired,
  clientError,
  filingStatus,
  ftwReadyToSend,
  isProcessing,
  missingHighCount,
  scheduleSelectionRequired,
}: {
  actionRequiredCount: number;
  actions?: ReactNode;
  bringForwardRequired: boolean;
  clientError: ClientFacingError | null;
  filingStatus: string;
  ftwReadyToSend: boolean;
  isProcessing: boolean;
  missingHighCount: number;
  scheduleSelectionRequired: boolean;
}) {
  let source = "User Review";
  let title = "Ready to select updates";
  let message = "Choose the changes you want to send to FT Williams.";
  let nextAction = "Unselected values remain unchanged.";
  let tone = "ready";

  if (isProcessing) {
    source = "Extraction";
    title = "Document processing is in progress";
    message = "The uploaded documents are being extracted and matched to field rules.";
    nextAction = "This page refreshes automatically when the review is ready.";
    tone = "ready";
  } else if (bringForwardRequired) {
    source = "FT Williams";
    title = "Current-year FT Williams record is missing";
    message = "Use Bring Forward for this plan in FT Williams, then refresh the current data here.";
    nextAction = "The target record must exist before its selected changes can be saved.";
    tone = "warning";
  } else if (clientError) {
    source = clientError.source || "FT Williams";
    title = clientError.title || "This filing needs attention";
    message = clientError.message;
    nextAction = clientError.next_action || "Review the affected field and retry the action.";
    tone = clientError.severity === "warning" ? "warning" : "error";
  } else if (scheduleSelectionRequired) {
    source = "FT Williams";
    title = "Choose the matching Schedule A";
    message = "FT Williams returned more than one Schedule A for this plan.";
    nextAction = "Confirm the carrier, contract, year, and sequence below.";
    tone = "warning";
  } else if (actionRequiredCount > 0) {
    title = `${actionRequiredCount} field${actionRequiredCount === 1 ? "" : "s"} require attention`;
    message = `${missingHighCount} high-priority field${missingHighCount === 1 ? " is" : "s are"} missing or unresolved.`;
    nextAction = "Review these items when needed. You can send other selected changes.";
    tone = "warning";
  } else if (filingStatus === "APPROVED" && ftwReadyToSend) {
    source = "FT Williams";
    title = "Ready to select updates";
    message = "Select the changes to send. Existing approval history is retained.";
    nextAction = "Send the update; the dashboard will verify every field automatically.";
  } else if (filingStatus === "APPROVED") {
    source = "FT Williams";
    title = "FT Williams check required";
    message = "FT Williams current data must be refreshed before selected changes can be saved.";
    nextAction = "Current data is checked again when you send.";
    tone = "warning";
  }

  return (
    <section className={`filing-guidance guidance-${tone}`} role={tone === "error" ? "alert" : "status"}>
      <div className="filing-guidance-icon">
        {tone === "ready" ? <CheckCircle2 size={21} /> : <AlertTriangle size={21} />}
      </div>
      <div className="filing-guidance-copy">
        <span className="filing-guidance-source">{source}</span>
        <strong>{title}</strong>
        <p>{message}</p>
        <small>{nextAction}</small>
      </div>
      {actions ? <div className="filing-guidance-actions">{actions}</div> : null}
    </section>
  );
}

function FTWEditabilityBanner({
  busy,
  onRefresh,
  planUrl,
  review,
}: {
  busy: boolean;
  onRefresh: () => void;
  planUrl: string;
  review: FTWilliamsReview;
}) {
  const lockStatus = String(review.ftw_locked_status || "Locked").trim();
  const signedStatus = String(review.ftw_signed_status || "").trim();
  const statusLabel = [lockStatus, signedStatus].filter(Boolean).join(" and ");
  return (
    <section className="ftw-editability-banner" role="alert" aria-label="FT Williams filing is not editable">
      <span className="ftw-editability-icon"><Lock size={18} /></span>
      <div className="ftw-editability-copy">
        <small>FT Williams editability</small>
        <strong>Send disabled: FT Williams filing is {statusLabel}.</strong>
        <p>Unlock the filing or use Amend Filing in FT Williams, then refresh its status here.</p>
      </div>
      <div className="ftw-editability-status" aria-label="FT Williams filing statuses">
        <span><Lock size={12} /> {lockStatus}</span>
        {signedStatus ? <span><ShieldCheck size={12} /> {signedStatus}</span> : null}
      </div>
      <div className="ftw-editability-actions">
        {planUrl ? (
          <a className="button secondary" href={planUrl} target="_blank" rel="noopener noreferrer">
            Open FT Williams <ExternalLink size={14} />
          </a>
        ) : null}
        <button className="button" type="button" disabled={busy} onClick={onRefresh}>
          {busy ? <InlineLoader label="Checking status" /> : <><RefreshCw size={14} /> Refresh status</>}
        </button>
      </div>
    </section>
  );
}

function FTWValidationBlockerBanner({
  count,
  fieldLabel,
  message,
  onFix,
}: {
  count: number;
  fieldLabel?: string;
  message?: string;
  onFix: () => void;
}) {
  return (
    <section className="ftw-validation-blocker-banner" role="alert" aria-label="FT Williams blocking validation issue">
      <span className="ftw-validation-blocker-icon"><AlertTriangle size={18} /></span>
      <div className="ftw-validation-blocker-copy">
        <small>Values needing correction</small>
        <strong>{count} issue{count === 1 ? "" : "s"} affect these values only</strong>
        {fieldLabel ? <span className="ftw-validation-field-name">{fieldLabel}</span> : null}
        <p>{message || "Correct or deselect the highlighted value before sending it to FT Williams."}</p>
        <span className="ftw-validation-policy">Correct or deselect affected values before sending. Other review items do not block selected changes.</span>
      </div>
      <button className="button danger" type="button" onClick={onFix}>
        <Edit3 size={14} /> Fix issue
      </button>
    </section>
  );
}

function ReviewPrimaryActions({
  bringForwardRequired,
  busy,
  decisionAction,
  filingStatus,
  showFtwSendAction,
  ftwReadyToSend,
  ftwSendBusy,
  onOpenBringForward,
  onPreviewXml,
  onQuery,
  onReEvaluate,
  onReject,
  onRetryExtraction,
  onSend,
  onOpenTechnical,
  queryBusy,
  retryBusy,
  rulesBusy,
  xmlBusy,
}: {
  bringForwardRequired: boolean;
  busy: boolean;
  decisionAction: "reject" | null;
  filingStatus: string;
  showFtwSendAction: boolean;
  ftwReadyToSend: boolean;
  ftwSendBusy: boolean;
  onOpenBringForward: () => void;
  onPreviewXml: () => void;
  onQuery: () => void;
  onReEvaluate: () => void;
  onReject: () => void;
  onRetryExtraction: () => void;
  onSend: () => void;
  onOpenTechnical: () => void;
  queryBusy: boolean;
  retryBusy: boolean;
  rulesBusy: boolean;
  xmlBusy: boolean;
}) {
  const failed = filingStatus === "FAILED";
  return (
    <div className="review-primary-actions" aria-label="Filing actions">
      {bringForwardRequired ? (
        <button className="button button-warn" type="button" disabled={busy} onClick={onOpenBringForward}>
          <ExternalLink size={16} /> Open FTW Bring Forward
        </button>
      ) : null}
      <button className="button secondary" type="button" disabled={queryBusy} onClick={onQuery}>
        {queryBusy ? <InlineLoader label="Fetching FTW" /> : <><Search size={16} /> Query FTW Current</>}
      </button>
      <button className="button danger" disabled={busy} onClick={onReject}>
        {decisionAction === "reject" ? <InlineLoader label="Rejecting" /> : "Reject"}
      </button>
      <button className="button secondary" type="button" onClick={onOpenTechnical}>
        <SlidersHorizontal size={16} /> More actions
      </button>
    </div>
  );
}

function WorkflowDetailDialog({
  actionRequiredCount,
  auditPdfBusy,
  busy,
  filing,
  foundCount,
  ftwCurrentLoaded,
  ftwReadyToSend,
  onClose,
  onOpenBringForward,
  onQuery,
  onViewAuditPDF,
  onSelectSchedule,
  onShowTab,
  scheduleCandidates,
  step,
  totalFields,
  willUpdateCount,
}: {
  actionRequiredCount: number;
  auditPdfBusy: boolean;
  busy: boolean;
  filing: FilingDetail;
  foundCount: number;
  ftwCurrentLoaded: boolean;
  ftwReadyToSend: boolean;
  onClose: () => void;
  onOpenBringForward: () => void;
  onQuery: () => void;
  onViewAuditPDF: () => void;
  onSelectSchedule: (payload: { ftw_seq_no?: string; carrier?: string; carrier_ein?: string; contract?: string; create_new?: boolean; schedule_desc?: string }) => void;
  onShowTab: (tab: ReviewTab) => void;
  scheduleCandidates: Array<Record<string, unknown>>;
  step: WorkflowStepKey;
  totalFields: number;
  willUpdateCount: number;
}) {
  const dialogRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, dialogRef, onClose);
  const stepNumber = ["INTAKE", "EXTRACTION", "FTW_LOADED", "REVIEW", "FTW_UPDATE"].indexOf(step) + 1;
  const titles: Record<WorkflowStepKey, string> = {
    INTAKE: "Intake",
    EXTRACTION: "Extraction",
    FTW_LOADED: "FTW loaded",
    REVIEW: "User review",
    FTW_UPDATE: "FT Williams verification",
  };
  const review = filing.ftw_review || null;
  const updateVerified = isVerifiedFTWilliamsUpdate(review);
  const submissionVerified = isVerifiedFTWilliamsSubmission(review);
  const eligibleChanges = willUpdateCount > 0 || Boolean(review?.broker_updates_pending);
  // A potential change count and an enabled preflight action do not establish
  // readiness. The backend owns destination and coupled-change prerequisites.
  const pendingUpdateLabel = review?.status === "UPDATE_FAILED" || filing.automation_status === "FAILED"
    ? "Update needs attention"
    : !eligibleChanges
      ? actionRequiredCount ? "Conflicts need review" : "No eligible changes"
      : filing.automation_status === "ACTION_NEEDED"
        ? "Action needed before sending"
        : filing.automation_status === "PROCESSING"
          ? "Checking selected changes"
          : filing.automation_status === "SAFE_TO_SEND" && ftwReadyToSend
            ? "Ready to send"
            : "Selected changes need checks";
  const attempted = review?.update_attempted_count || 0;
  const confirmed = review?.update_confirmed_count || 0;
  const remaining = review?.update_remaining_count || 0;
  const packageCount = filing.package_document_count || 1;
  const scheduleAIsNew = Boolean(review?.schedule_a_match?.create_new);
  const newScheduleIdentity = scheduleACreationIdentity(review);
  const newScheduleIdentityReady = Boolean(
    newScheduleIdentity.carrier
    && newScheduleIdentity.carrierEin
    && newScheduleIdentity.naic
    && newScheduleIdentity.contract,
  );
  const preservedScheduleCount = review?.schedule_a_records?.length || 0;
  const currentScheduleSequence = textValue(review?.schedule_a_match?.ftw_seq_no);
  const [showCreateNewConfirmation, setShowCreateNewConfirmation] = useState(false);
  const [selectedScheduleIndex, setSelectedScheduleIndex] = useState(() => {
    const currentIndex = scheduleCandidates.findIndex((candidate) => textValue(candidate.ftw_seq_no) === currentScheduleSequence);
    return currentIndex >= 0 ? String(currentIndex) : "";
  });
  const selectedSchedule = selectedScheduleIndex === "" ? null : scheduleCandidates[Number(selectedScheduleIndex)] || null;
  const scheduleMatchSelected = Boolean(review?.schedule_a_match);
  const canChooseScheduleA = Boolean(
    review?.current_query_success
    && !review?.bring_forward_required,
  ) || scheduleCandidates.length > 0;
  const scheduleDecisionRequired = Boolean(
    (review?.current_query_success || ftwCurrentLoaded)
    && !scheduleMatchSelected
    && (canChooseScheduleA || review?.bring_forward_required),
  );
  const matchSource = textValue(review?.schedule_a_match?.source).toUpperCase();
  const recommendedSequence = scheduleMatchSelected && !["MANUAL", "NEW_SCHEDULE_A"].includes(matchSource)
    ? currentScheduleSequence
    : "";
  const selectedScheduleScore = textValue(selectedSchedule?.score) || textValue(review?.schedule_a_match?.score) || "Not scored";
  const rawMatchReasons = review?.schedule_a_match?.match_reasons;
  const selectedScheduleReasons = Array.isArray(rawMatchReasons)
    ? rawMatchReasons.map(textValue).filter(Boolean).join(", ")
    : "";
  const selectedScheduleLabel = scheduleAIsNew
    ? ["New Schedule A", newScheduleIdentity.carrier, newScheduleIdentity.contract && `Contract ${newScheduleIdentity.contract}`].filter(Boolean).join(" · ")
    : selectedSchedule
    ? textValue(selectedSchedule.carrier) || textValue(selectedSchedule.description) || `FTW sequence ${textValue(selectedSchedule.ftw_seq_no)}`
    : currentScheduleSequence
      ? formatScheduleAMatch(review?.schedule_a_match)
      : "No Schedule A selected";
  const footerNotes: Record<WorkflowStepKey, string> = {
    INTAKE: `${packageCount} document${packageCount === 1 ? "" : "s"} received from ${filing.intake_source || "ShareFile"}`,
    EXTRACTION: `${foundCount} of ${totalFields} fields extracted`,
    FTW_LOADED: selectedScheduleLabel,
    REVIEW: actionRequiredCount ? `${actionRequiredCount} field${actionRequiredCount === 1 ? "" : "s"} still require action` : "Review complete",
    FTW_UPDATE: submissionVerified ? `${confirmed} field${confirmed === 1 ? "" : "s"} verified${updateVerified ? "" : " · filing incomplete"}` : "Update not yet verified",
  };

  function handleScheduleChange(index: string) {
    setShowCreateNewConfirmation(false);
    setSelectedScheduleIndex(index);
    if (index === "") return;
    const candidate = scheduleCandidates[Number(index)];
    if (!candidate) return;
    onSelectSchedule({
      ftw_seq_no: textValue(candidate.ftw_seq_no) || undefined,
      carrier: textValue(candidate.carrier) || undefined,
      carrier_ein: textValue(candidate.carrier_ein) || undefined,
      contract: textValue(candidate.contract) || undefined,
    });
  }

  function confirmCreateNewScheduleA() {
    if (!newScheduleIdentityReady || busy) return;
    setShowCreateNewConfirmation(false);
    setSelectedScheduleIndex("");
    onSelectSchedule({
      carrier: newScheduleIdentity.carrier,
      carrier_ein: newScheduleIdentity.carrierEin,
      contract: newScheduleIdentity.contract,
      create_new: true,
    });
  }

  return (
    <div className="workflow-dialog-backdrop" role="presentation">
      <section ref={dialogRef} tabIndex={-1} className="workflow-dialog" role="dialog" aria-modal="true" aria-labelledby="workflow-dialog-title">
        <header>
          <span className="workflow-dialog-number">{stepNumber}</span>
          <div>
            <small>Workflow step</small>
            <h2 id="workflow-dialog-title">{titles[step]}</h2>
          </div>
          <button type="button" className="icon-button" aria-label="Close workflow details" onClick={onClose}><X size={18} /></button>
        </header>
        <div className="workflow-dialog-body">
          {step === "INTAKE" ? (
            <>
              <WorkflowStatus tone="success" label="Package received" />
              <p className="workflow-explanation">The Schedule A and Plan Worksheet package has been received and is tracked as one filing.</p>
              <WorkflowActivity items={[
                formatFilingDisplayName(filing.file_name),
                `${packageCount} document${packageCount === 1 ? "" : "s"} received`,
                `${filing.intake_source || "ShareFile"} intake connected`,
              ]} />
            </>
          ) : null}

          {step === "EXTRACTION" ? (
            <>
              <WorkflowStatus tone={foundCount ? "success" : "warning"} label={foundCount ? "Extraction complete" : "Extraction in progress"} />
              <p className="workflow-explanation">Published field rules and Schedule A aliases guide extraction. The resulting values appear in the Extracted column.</p>
              <WorkflowActivity items={[
                `${foundCount} of ${totalFields} fields extracted`,
                `${filing.extraction_provider || "Extraction service"} completed the document review`,
                `${percent(filing.overall_confidence)} overall confidence`,
              ]} />
            </>
          ) : null}

          {step === "FTW_LOADED" ? (
            <>
              <WorkflowStatus
                tone={scheduleDecisionRequired || !ftwCurrentLoaded ? "warning" : "success"}
                label={scheduleAIsNew ? "New Schedule A prepared" : scheduleMatchSelected ? "Best match selected" : scheduleDecisionRequired ? "Needs your decision" : ftwCurrentLoaded ? "FTW current data loaded" : "Processing"}
              />
              {scheduleMatchSelected ? (
                <div className="workflow-schedule-match-summary">
                  <span><CheckCircle2 aria-hidden="true" size={14} /> {scheduleAIsNew ? "New Schedule A" : "Selected Schedule A"}</span>
                  <strong>{selectedScheduleLabel}</strong>
                  <small>
                    {scheduleAIsNew ? <span>{preservedScheduleCount} existing Schedule A record{preservedScheduleCount === 1 ? "" : "s"} will stay unchanged</span> : <span>Match score {selectedScheduleScore}</span>}
                    {!scheduleAIsNew && selectedScheduleReasons ? <span>Matched by {selectedScheduleReasons}</span> : null}
                  </small>
                </div>
              ) : scheduleDecisionRequired && review?.bring_forward_required ? (
                <p className="workflow-schedule-decision-note">
                  FT Williams has no current Schedule A for this filing. Complete Bring Forward in FT Williams, then refresh the current data.
                </p>
              ) : scheduleDecisionRequired ? (
                <p className="workflow-schedule-decision-note">
                  FT Williams returned {scheduleCandidates.length} possible Schedule A {scheduleCandidates.length === 1 ? "record" : "records"}, but none passed the safe identity match. Choose the correct record to continue.
                </p>
              ) : null}
              {canChooseScheduleA ? (
                <WorkflowScheduleSelect
                  busy={busy}
                  candidates={scheduleCandidates}
                  createNewSelected={scheduleAIsNew}
                  newScheduleLabel={newScheduleIdentity.carrier || "Uploaded Schedule A"}
                  recommendedSequence={recommendedSequence}
                  selectedIndex={selectedScheduleIndex}
                  onChange={handleScheduleChange}
                  onCreateNew={() => setShowCreateNewConfirmation(true)}
                />
              ) : null}
              {showCreateNewConfirmation ? (
                <NewScheduleAConfirmation
                  busy={busy}
                  identity={newScheduleIdentity}
                  identityReady={newScheduleIdentityReady}
                  onCancel={() => setShowCreateNewConfirmation(false)}
                  onConfirm={confirmCreateNewScheduleA}
                  preservedScheduleCount={preservedScheduleCount}
                />
              ) : null}
              <p className="workflow-explanation">ERISAPros fetches current FT Williams values so extracted and existing data can be compared.</p>
              <WorkflowActivity items={[
                `${foundCount} of ${totalFields} fields extracted`,
                review?.customer_id ? "FT Williams plan connection active" : "FT Williams plan match pending",
                ftwCurrentLoaded ? "Current values loaded automatically" : "Current values are ready to refresh",
                `Filing is ${review?.ftw_editable === false ? "locked" : review?.ftw_editable === true ? "editable" : "awaiting editability check"}`,
              ]} />
              <div className="workflow-dialog-actions">
                {review?.bring_forward_required ? <button className="button secondary" type="button" disabled={busy} onClick={onOpenBringForward}>Open FTW Bring Forward</button> : null}
                <button className="button secondary" type="button" disabled={busy} onClick={onQuery}><Search size={15} /> Refresh FTW Data</button>
              </div>
            </>
          ) : null}

          {step === "REVIEW" ? (
            <>
              <WorkflowStatus tone={actionRequiredCount ? "warning" : "success"} label={actionRequiredCount ? "Needs review" : "Review complete"} />
              {canChooseScheduleA ? (
                <WorkflowScheduleSelect
                  busy={busy}
                  candidates={scheduleCandidates}
                  createNewSelected={scheduleAIsNew}
                  newScheduleLabel={newScheduleIdentity.carrier || "Uploaded Schedule A"}
                  recommendedSequence={recommendedSequence}
                  selectedIndex={selectedScheduleIndex}
                  onChange={handleScheduleChange}
                  onCreateNew={() => setShowCreateNewConfirmation(true)}
                />
              ) : null}
              {showCreateNewConfirmation ? (
                <NewScheduleAConfirmation
                  busy={busy}
                  identity={newScheduleIdentity}
                  identityReady={newScheduleIdentityReady}
                  onCancel={() => setShowCreateNewConfirmation(false)}
                  onConfirm={confirmCreateNewScheduleA}
                  preservedScheduleCount={preservedScheduleCount}
                />
              ) : null}
              <WorkflowReviewCenter
                actionRequiredCount={actionRequiredCount}
                onShowTab={onShowTab}
                review={review}
                totalFields={totalFields}
                willUpdateCount={willUpdateCount}
              />
            </>
          ) : null}


          {step === "FTW_UPDATE" ? (
            <>
              <WorkflowStatus
                tone={updateVerified ? "success" : submissionVerified || review?.status === "UPDATE_UNKNOWN" || ftwReadyToSend ? "warning" : "neutral"}
                label={updateVerified ? "Update verified" : submissionVerified ? "Selected updates verified · filing incomplete" : review?.update_access_status === "GRANTED" ? "Accepted · verification needs attention" : review?.status === "UPDATE_UNKNOWN" ? "Verification required" : pendingUpdateLabel}
              />
              <p className="workflow-explanation">After sending, ERISAPros refreshes FT Williams and verifies every returned value automatically.</p>
              <WorkflowActivity items={[
                review?.update_access_status === "GRANTED" ? "FT Williams accepted the update" : "FT Williams has not accepted an update yet",
                `${attempted} field${attempted === 1 ? "" : "s"} attempted`,
                `${confirmed} field${confirmed === 1 ? "" : "s"} verified`,
                `${remaining} field${remaining === 1 ? "" : "s"} need review`,
                review?.schema_validation_results?.length
                  ? review.schema_validation_results.every((result) => result.valid)
                    ? "Outgoing FTW schema validation passed"
                    : "Outgoing FTW schema validation needs attention"
                  : "Outgoing FTW schema validation not run",
                review?.edit_check_baseline_success === true
                  ? "Baseline Edit Checks passed"
                  : review?.edit_check_baseline_success === false
                    ? `${review.edit_check_baseline_issues?.length || 0} baseline FT issue${review.edit_check_baseline_issues?.length === 1 ? "" : "s"} recorded as warning${review.edit_check_baseline_issues?.length === 1 ? "" : "s"}`
                    : "Baseline Edit Checks not run",
                review?.edit_check_final_success === true
                  ? "Final Edit Checks passed"
                  : review?.edit_check_final_success === false
                    ? ftwEditCheckOutcome(review)?.title || "Final Edit Checks need attention"
                    : "Final Edit Checks not run",
              ]} />
              {(review?.schema_validation_results || []).flatMap((result) => result.issues || []).length ? (
                <div className="workflow-result-list" aria-label="FT Williams schema validation issues">
                  {(review?.schema_validation_results || []).flatMap((result) => result.issues || []).map((issue, index) => (
                    <div key={`${issue.tag}-${index}`} className="needs-review">
                      <AlertTriangle size={16} />
                      <span><strong>{issue.tag}: {issue.value || "blank"}</strong><small>{issue.reason} Expected: {issue.expected_format || "documented FT format"}. {issue.correction || ""}</small></span>
                    </div>
                  ))}
                </div>
              ) : null}
              {(review?.update_results || []).length ? (
                <div className="workflow-result-list">
                  {(review?.update_results || []).map((result, index) => (
                    <div key={result.field_id || result.tag || index} className={result.status === "VERIFIED" ? "verified" : "needs-review"}>
                      {result.status === "VERIFIED" ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                      <span className="verification-result-copy"><strong>{result.label}</strong><small>{verificationResultDetail(result)}</small><SentExtractionWarning result={result} review={review!} /></span>
                    </div>
                  ))}
                </div>
              ) : null}
              {review?.audit_pdf_status === "AVAILABLE" ? (
                <div className="workflow-dialog-actions">
                  <button className="button secondary" type="button" disabled={auditPdfBusy} aria-busy={auditPdfBusy} onClick={onViewAuditPDF}>
                    {auditPdfBusy ? <InlineLoader label="Preparing verified PDF" /> : <><FileText size={15} /> View verified PDF</>}
                  </button>
                  {review.audit_pdf_sha256 ? <small>SHA-256 {review.audit_pdf_sha256.slice(0, 12)}…</small> : null}
                </div>
              ) : review?.audit_pdf_status === "FAILED" ? (
                <p className="workflow-schedule-decision-note">The FTW update was verified, but PDF evidence could not be generated: {review.audit_pdf_error}</p>
              ) : null}
            </>
          ) : null}
        </div>
        <footer>
          <span className="workflow-dialog-footer-note">{footerNotes[step]}</span>
          <div className="workflow-dialog-footer-actions">
            <button className="button secondary" type="button" onClick={onClose}>Done</button>
          </div>
        </footer>
      </section>
    </div>
  );
}

function WorkflowStatus({ label, tone }: { label: string; tone: "neutral" | "success" | "warning" }) {
  return <span className={`workflow-status-pill workflow-status-pill-${tone}`}>{label}</span>;
}

function WorkflowActivity({ items }: { items: string[] }) {
  return (
    <section className="workflow-step-activity" aria-label="Step activity">
      <h3>Step activity</h3>
      {items.map((item, index) => <div key={`${item}-${index}`}><span aria-hidden="true" />{item}</div>)}
    </section>
  );
}

function WorkflowScheduleSelect({
  busy,
  candidates,
  createNewSelected,
  newScheduleLabel,
  onChange,
  onCreateNew,
  recommendedSequence,
  selectedIndex,
}: {
  busy: boolean;
  candidates: Array<Record<string, unknown>>;
  createNewSelected: boolean;
  newScheduleLabel: string;
  onChange: (index: string) => void;
  onCreateNew: () => void;
  recommendedSequence: string;
  selectedIndex: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  const selectedCandidate = selectedIndex === "" ? null : candidates[Number(selectedIndex)] || null;
  const selectedLabel = createNewSelected
    ? `New Schedule A · ${newScheduleLabel}`
    : selectedCandidate
    ? [
      textValue(selectedCandidate.carrier) || textValue(selectedCandidate.description) || "Schedule A",
      textValue(selectedCandidate.contract) && `Contract ${textValue(selectedCandidate.contract)}`,
      textValue(selectedCandidate.ftw_seq_no) && `Seq ${textValue(selectedCandidate.ftw_seq_no)}`,
    ].filter(Boolean).join(" · ")
    : "Select Schedule A";

  useEffect(() => {
    function closeOnOutsidePointer(event: PointerEvent) {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    }
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", closeOnOutsidePointer);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsidePointer);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, []);

  return (
    <div className="workflow-schedule-select" ref={ref}>
      <span className="workflow-schedule-label" id="workflow-schedule-candidate-label">{selectedCandidate ? "Selected Schedule A" : "Choose Schedule A"}</span>
      <button
        aria-controls="workflow-schedule-candidate-menu"
        aria-expanded={open}
        aria-haspopup="listbox"
        className="workflow-schedule-trigger"
        disabled={busy}
        onClick={() => setOpen((current) => !current)}
        type="button"
      >
        <span>{selectedLabel}</span>
        <ChevronDown size={14} />
      </button>
      {open ? (
        <div
          aria-labelledby="workflow-schedule-candidate-label"
          className="workflow-schedule-menu"
          id="workflow-schedule-candidate-menu"
          role="listbox"
        >
          {candidates.map((candidate, index) => {
            const carrier = textValue(candidate.carrier) || textValue(candidate.description) || "Schedule A";
            const contract = textValue(candidate.contract);
            const sequence = textValue(candidate.ftw_seq_no);
            const score = textValue(candidate.score);
            const recommended = Boolean(recommendedSequence && sequence === recommendedSequence);
            const hasCurrentData = candidate.has_current_data === true;
            const selected = selectedIndex === String(index);
            return (
              <button
                aria-selected={selected}
                className={[selected ? "selected" : "", recommended ? "recommended" : ""].filter(Boolean).join(" ")}
                key={sequence || `${carrier}-${index}`}
                onClick={() => {
                  onChange(String(index));
                  setOpen(false);
                }}
                role="option"
                type="button"
              >
                <span className="workflow-schedule-candidate-copy">
                  <span className="workflow-schedule-candidate-heading">
                    <strong>{carrier}</strong>
                    {recommended ? <span className="workflow-schedule-recommended"><Sparkles aria-hidden="true" size={10} /> Recommended</span> : null}
                  </span>
                  <small>{[contract && `Contract ${contract}`, sequence && `Seq ${sequence}`].filter(Boolean).join(" · ") || "Schedule details unavailable"}</small>
                  <span className="workflow-schedule-candidate-meta">
                    <span className={hasCurrentData ? "loaded" : "unavailable"}>
                      {hasCurrentData ? <CheckCircle2 aria-hidden="true" size={11} /> : <AlertTriangle aria-hidden="true" size={11} />}
                      {hasCurrentData ? "Current data loaded" : "Details unavailable"}
                    </span>
                    {score ? <span className="score">Match score {score}</span> : null}
                  </span>
                </span>
                {selected ? <span className="workflow-schedule-selected"><Check aria-hidden="true" size={14} /></span> : null}
              </button>
            );
          })}
          <button
            aria-selected={createNewSelected}
            className={`workflow-schedule-create-option ${createNewSelected ? "selected" : ""}`}
            disabled={busy}
            onClick={() => {
              onCreateNew();
              setOpen(false);
            }}
            role="option"
            type="button"
          >
            <span className="workflow-schedule-create-icon"><Plus aria-hidden="true" size={15} /></span>
            <span className="workflow-schedule-candidate-copy">
              <strong>Create new Schedule A</strong>
              <small>Use the reviewed extracted values as a separate FT Williams record.</small>
              <span className="workflow-schedule-create-safety"><ShieldCheck aria-hidden="true" size={11} /> Existing schedules stay unchanged</span>
            </span>
          </button>
        </div>
      ) : null}
      <small>{candidates.length} existing Schedule A filing{candidates.length === 1 ? "" : "s"} available · create new when none matches</small>
    </div>
  );
}

function WorkflowReviewCenter({
  actionRequiredCount,
  onShowTab,
  review,
  totalFields,
  willUpdateCount,
}: {
  actionRequiredCount: number;
  onShowTab: (tab: ReviewTab) => void;
  review: FTWilliamsReview | null;
  totalFields: number;
  willUpdateCount: number;
}) {
  const reviewComplete = actionRequiredCount === 0;
  return (
    <div className="workflow-review-center">
      <section className="workflow-review-panel workflow-user-review-panel">
        <header>
          <span className={reviewComplete ? "complete" : "attention"}>
            {reviewComplete ? <CheckCircle2 size={17} /> : <ClipboardCheck size={17} />}
          </span>
          <div>
            <small>User review</small>
            <strong>{reviewComplete ? "All field decisions are complete" : `${actionRequiredCount} field${actionRequiredCount === 1 ? "" : "s"} require attention`}</strong>
          </div>
        </header>
        <p>{reviewComplete ? "Choose the reviewed values you want to send." : "You can send selected changes while other fields still need review."}</p>
        <div className="workflow-review-metrics" aria-label="User review counts">
          <span><small>Action required</small><strong>{actionRequiredCount}</strong></span>
          <span><small>Will update FTW</small><strong>{willUpdateCount}</strong></span>
          <span><small>Compared</small><strong>{totalFields}</strong></span>
        </div>
        <div className="workflow-dialog-actions">
          {actionRequiredCount ? <button className="button" type="button" onClick={() => onShowTab("NEEDS_DECISION")}>Review decisions</button> : null}
          <button className="button secondary" type="button" onClick={() => onShowTab("WILL_UPDATE")}>Review FTW updates</button>
        </div>
      </section>
      <FTWVerificationSummary review={review} onReview={() => onShowTab("NEEDS_DECISION")} compact />
    </div>
  );
}

function ReviewStatusDrawer({ children, onClose }: { children: ReactNode; onClose: () => void }) {
  const drawerRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, drawerRef, onClose);
  return (
    <div className="technical-drawer-backdrop" role="presentation">
      <aside ref={drawerRef} tabIndex={-1} className="technical-review-drawer review-status-drawer" role="dialog" aria-modal="true" aria-labelledby="review-status-title">
        <header>
          <div><h2 id="review-status-title">What needs attention</h2><p>Review these items or send other selected changes.</p></div>
          <button type="button" className="icon-button" aria-label="Close review status details" onClick={onClose}><X size={18} /></button>
        </header>
        <div className="review-status-body">{children}</div>
      </aside>
    </div>
  );
}

function TechnicalReviewDrawer({
  busy,
  canSendUpdate,
  filing,
  onClose,
  onPreparePreview,
  onPreviewXml,
  onQueryCurrent,
  onReEvaluate,
  onRetryExtraction,
  onSaveManualMatch,
  onSelectScheduleMatch,
  onSendUpdate,
  sendBusy,
}: {
  busy: boolean;
  canSendUpdate: boolean;
  filing: FilingDetail;
  onClose: () => void;
  onPreparePreview: () => void;
  onPreviewXml: () => void;
  onQueryCurrent: () => void;
  onReEvaluate: () => void;
  onRetryExtraction: () => void;
  onSaveManualMatch: (payload: { customer_id?: string; plan_id?: string; ftw_customer_id?: string; ftw_plan_id?: string; ftw_browser_customer_id?: string; ftw_browser_plan_id?: string; ftw_plan_url?: string; year?: string }) => void;
  onSelectScheduleMatch: (payload: { ftw_seq_no?: string; carrier?: string; carrier_ein?: string; contract?: string; create_new?: boolean; schedule_desc?: string }) => void;
  onSendUpdate: () => void;
  sendBusy: boolean;
}) {
  const drawerRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, drawerRef, onClose);
  return (
    <div className="technical-drawer-backdrop" role="presentation">
      <aside ref={drawerRef} tabIndex={-1} className="technical-review-drawer" role="dialog" aria-modal="true" aria-labelledby="technical-drawer-title">
        <header>
          <div>
            <span className="eyebrow">Administrator workspace</span>
            <h2 id="technical-drawer-title">Technical details</h2>
            <p>FT Williams matching, processing logs, and XML.</p>
          </div>
          <button type="button" className="icon-button" aria-label="Close technical details" onClick={onClose}><X size={18} /></button>
        </header>
        <div className="technical-drawer-toolbar">
          <button className="button secondary" type="button" disabled={busy} onClick={onReEvaluate}><Sparkles size={15} /> Re-evaluate rules</button>
          <button className="button secondary" type="button" disabled={busy} onClick={onRetryExtraction}><RefreshCw size={15} /> Retry extraction</button>
          <button className="button secondary" type="button" disabled={busy} onClick={onPreviewXml}><FileText size={15} /> Regenerate XML</button>
        </div>
        <div className="technical-drawer-body">
          <FTWilliamsComparisonPanel
            review={filing.ftw_review || null}
            busy={busy}
            sendBusy={sendBusy}
            canSendUpdate={canSendUpdate}
            onPreparePreview={onPreparePreview}
            onQueryCurrent={onQueryCurrent}
            onSaveManualMatch={onSaveManualMatch}
            onSelectScheduleMatch={onSelectScheduleMatch}
            onSendUpdate={onSendUpdate}
          />
          <details className="review-xml card">
            <summary><span><ChevronDown size={16} /> Processing logs</span></summary>
            <div className="audit-log-list">
              {(filing.jobs || []).map((job) => <div key={job.id} className="audit-log-row"><strong>{job.status.replaceAll("_", " ")}</strong><span>{job.provider} attempt {job.attempts || 0}/{job.max_attempts}</span>{job.last_error ? <small>{job.last_error}</small> : null}</div>)}
              {(filing.audit_logs || []).map((log) => <div key={log.id} className="audit-log-row"><strong>{log.event.replaceAll("_", " ")}</strong><span>{log.message}</span><small>{formatDate(log.created_at)}</small></div>)}
              {!(filing.jobs || []).length && !(filing.audit_logs || []).length ? <p className="subtle">No logs yet.</p> : null}
            </div>
          </details>
          <details className="review-xml card">
            <summary><span><ChevronDown size={16} /> Technical XML preview</span></summary>
            <pre className="xml">{filing.proposed_xml || "XML will appear after extraction."}</pre>
          </details>
        </div>
      </aside>
    </div>
  );
}

function ScheduleASelectionStep({
  busy,
  candidates,
  onSelect,
}: {
  busy: boolean;
  candidates: Array<Record<string, unknown>>;
  onSelect: (payload: { ftw_seq_no?: string; carrier?: string; carrier_ein?: string; contract?: string }) => void;
}) {
  return (
    <section className="schedule-selection-step" aria-labelledby="schedule-selection-title">
      <div className="schedule-selection-head">
        <div>
          <span className="eyebrow">Required step</span>
          <h2 id="schedule-selection-title">Select the matching Schedule A</h2>
          <p>Compare the carrier, contract, plan year, and FTW sequence. The strongest match is shown first.</p>
        </div>
        <span>{candidates.length} candidates</span>
      </div>
      <div className="schedule-selection-grid">
        {candidates.map((candidate, index) => {
          const seq = textValue(candidate.ftw_seq_no);
          const carrier = textValue(candidate.carrier) || textValue(candidate.description) || "Carrier unavailable";
          const contract = textValue(candidate.contract) || "No contract number";
          const year = textValue(candidate.year) || [textValue(candidate.plan_year_begin), textValue(candidate.plan_year_end)].filter(Boolean).join(" – ") || "Year unavailable";
          return (
            <article className={index === 0 ? "recommended" : ""} key={seq || `${carrier}-${index}`}>
              <div>
                {index === 0 ? <span className="schedule-recommended">Recommended</span> : null}
                <strong>{carrier}</strong>
                <small>Contract {contract}</small>
                <small>{year}</small>
              </div>
              <div className="schedule-selection-action">
                <span>FTW sequence {seq || "—"}</span>
                <button
                  className="button secondary"
                  type="button"
                  disabled={busy || !seq}
                  onClick={() => onSelect({
                    ftw_seq_no: seq,
                    carrier: textValue(candidate.carrier) || undefined,
                    carrier_ein: textValue(candidate.carrier_ein) || undefined,
                    contract: textValue(candidate.contract) || undefined,
                  })}
                >
                  Select Schedule A
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

function FTWVerificationSummary({ review, onReview, compact = false }: { review: FTWilliamsReview | null; onReview: () => void; compact?: boolean }) {
  const attempted = review?.update_attempted_count || 0;
  const accepted = review?.update_access_status === "GRANTED";
  const verificationAttempted = Boolean(review?.update_verification_attempted);
  const confirmed = review?.update_confirmed_count || 0;
  const remaining = review?.update_remaining_count || 0;
  const results = review?.update_results || [];
  const complete = attempted > 0 && remaining === 0 && review?.update_verification_success === true;
  const validationOutcome = ftwEditCheckOutcome(review);
  const finalEditCheckIssues = review?.edit_check_final_issues || [];

  if (compact && !verificationAttempted) {
    return (
      <section className="workflow-review-panel workflow-verification-panel waiting" aria-label="FT Williams verification">
        <header>
          <span><ShieldCheck size={17} /></span>
          <div>
            <small>FT Williams verification</small>
            <strong>{accepted ? "FT Williams accepted the update" : "Waiting for an FT Williams update"}</strong>
          </div>
        </header>
        <p>{accepted ? "The request was accepted, but the saved values are not confirmed yet." : "Verification results will appear here automatically after data is sent to FT Williams."}</p>
      </section>
    );
  }

  if (!verificationAttempted && !accepted) return null;

  if (compact) {
    return (
      <section className={`workflow-review-panel workflow-verification-panel ${complete ? "complete" : "attention"}`} aria-label="FT Williams verification">
        <header>
          <span>{complete ? <CheckCircle2 size={17} /> : <AlertTriangle size={17} />}</span>
          <div>
            <small>FT Williams verification</small>
            <strong>{complete ? `${confirmed} field${confirmed === 1 ? "" : "s"} updated and verified` : accepted ? "FT Williams accepted the update · verification needs attention" : `${confirmed} field${confirmed === 1 ? "" : "s"} updated · ${remaining} need review`}</strong>
          </div>
        </header>
        <p>The dashboard refreshed FT Williams and compared every returned value automatically.</p>
        <div className="workflow-review-metrics" aria-label="FT Williams verification counts">
          <span><small>Attempted</small><strong>{attempted}</strong></span>
          <span><small>Verified</small><strong>{confirmed}</strong></span>
          <span><small>Need review</small><strong>{remaining}</strong></span>
        </div>
        {results.length ? (
          <details className="workflow-verification-results" open={!complete}>
            <summary>View field results</summary>
            <div>
              {results.map((result, index) => (
                <article className={result.status === "VERIFIED" ? "verified" : "needs-correction"} key={result.field_id || result.tag || index}>
                  {result.status === "VERIFIED" ? <Check size={14} /> : <AlertTriangle size={14} />}
                  <span><strong>{result.label}</strong><small>{verificationResultDetail(result)}</small><SentExtractionWarning result={result} review={review!} /></span>
                </article>
              ))}
            </div>
          </details>
        ) : null}
        {validationOutcome ? (
          <div className={`ftw-validation-outcome ${validationOutcome.tone}`}>
            <strong>{validationOutcome.title}</strong>
            <small>{validationOutcome.detail}</small>
            {review?.edit_check_final_success === false || finalEditCheckIssues.length ? (
              <FTWilliamsDiagnostic
                editCheckIssues={finalEditCheckIssues}
                message={validationOutcome.summary}
                operations={review?.update_diagnostics || []}
              />
            ) : null}
          </div>
        ) : null}
        {!complete ? <div className="workflow-dialog-actions"><button className="button secondary" type="button" onClick={onReview}>Review remaining fields</button></div> : null}
      </section>
    );
  }

  return (
    <section className={`ftw-verification-summary ${complete ? "complete" : "partial"}`} role="status">
      <div className="ftw-verification-icon">{complete ? <CheckCircle2 size={22} /> : <AlertTriangle size={22} />}</div>
      <div className="ftw-verification-copy">
        <span>FT Williams verification</span>
        <strong>{complete ? `FT Williams updated successfully — ${confirmed} field${confirmed === 1 ? "" : "s"} verified` : accepted ? "FT Williams accepted the update — read-back verification needs attention" : `${confirmed} field${confirmed === 1 ? "" : "s"} updated — ${remaining} need review`}</strong>
        <small>The dashboard refreshed FT Williams and compared the returned values automatically.</small>
        {results.length ? (
          <details>
            <summary>View field results</summary>
            <div className="ftw-verification-results">
              {results.map((result, index) => (
                <div className={result.status === "VERIFIED" ? "verified" : "needs-correction"} key={result.field_id || result.tag || index}>
                  <span>{result.status === "VERIFIED" ? <Check size={14} /> : <AlertTriangle size={14} />}</span>
                  <strong>{result.label}</strong>
                  <small>{verificationResultDetail(result)}</small>
                  <SentExtractionWarning result={result} review={review!} />
                </div>
              ))}
            </div>
          </details>
        ) : null}
        {validationOutcome ? (
          <div className={`ftw-validation-outcome ${validationOutcome.tone}`}>
            <strong>{validationOutcome.title}</strong>
            <small>{validationOutcome.detail}</small>
          </div>
        ) : null}
      </div>
      {!complete ? <button className="button secondary" type="button" onClick={onReview}>Review remaining fields</button> : null}
    </section>
  );
}

function SentExtractionWarning({ result, review }: {
  result: NonNullable<FTWilliamsReview["update_results"]>[number];
  review: FTWilliamsReview;
}) {
  const warnings = sentExtractionWarnings(result, review);
  if (!warnings.length) return null;
  const explanation = `${warnings.join(" ")} This is an informational extraction note; the sent value was verified in FT Williams. No action is required.`;
  return <span className="sent-extraction-warning" tabIndex={0} title={explanation} aria-label={`Low confidence. ${explanation}`}>Low confidence</span>;
}

function verificationResultDetail(
  result: NonNullable<FTWilliamsReview["update_results"]>[number],
) {
  if (result.status === "VERIFIED") {
    return `Updated and verified: ${result.returned_value || result.sent_value || "selected value"}.`;
  }
  const sent = result.sent_value || "selected value";
  const returned = result.returned_value || "not returned";
  return `Not updated. Sent: ${sent}. FT Williams returned: ${returned}. ${result.reason || "The values do not match after refresh."}`;
}

function ftwEditCheckOutcome(review: FTWilliamsReview | null | undefined): {
  detail: string;
  summary: string;
  title: string;
  tone: "attention" | "warning";
} | null {
  switch (review?.edit_check_validation_status) {
    case "EXISTING_ISSUES":
      return {
        title: "Update verified — existing FT Williams issues remain",
        summary: "The selected data was updated and verified. Existing FT Williams validation issues remain.",
        detail: "These issues existed before this update and did not prevent the selected values from being saved.",
        tone: "warning",
      };
    case "IMPROVED":
      return {
        title: "Update verified — fewer FT Williams issues remain",
        summary: "The selected data was updated and verified, and some existing FT Williams issues were resolved.",
        detail: "Any remaining validation issues can be corrected separately.",
        tone: "warning",
      };
    case "NEW_ISSUES":
      return {
        title: "Update verified — new FT Williams validation issues need attention",
        summary: "The selected data was updated and verified, but final FT Williams checks reported new issues.",
        detail: "Review the new issues before the filing is finalized. The verified update itself was successful.",
        tone: "attention",
      };
    case "CHECK_UNAVAILABLE":
    case "CANNOT_COMPARE":
      return {
        title: "Update verified — FT Williams validation could not be confirmed",
        summary: "The selected data was updated and verified, but FT Williams validation results were unavailable.",
        detail: "Run Edit Checks again before the filing is finalized.",
        tone: "attention",
      };
    default:
      return null;
  }
}

function PanelHeading({ icon, title }: { icon: ReactNode; title: string }) {
  return (
    <div className="approval-panel-heading">
      {icon}
      <strong>{title}</strong>
    </div>
  );
}

function PackageDocumentCard({
  compact,
  confidence,
  found,
  label,
  missing,
  source,
  title,
}: {
  compact?: boolean;
  confidence: string;
  found?: number;
  label: string;
  missing?: number;
  source: string;
  title: string;
}) {
  return (
    <div className={`package-document-card ${compact ? "compact" : ""}`}>
      <div className="package-document-top">
        <FileText size={18} />
        <span>{label}</span>
      </div>
      <strong>{title}</strong>
      <dl>
        <div>
          <dt>Source</dt>
          <dd>{source}</dd>
        </div>
        <div>
          <dt>Confidence</dt>
          <dd>{confidence}</dd>
        </div>
      </dl>
      {typeof found === "number" ? (
        <div className="package-document-counts">
          <span><strong>{found}</strong> found</span>
          <span><strong>{missing ?? 0}</strong> missing</span>
        </div>
      ) : null}
    </div>
  );
}

function ReviewCountTab({
  active,
  count,
  icon,
  label,
  onClick,
}: {
  active: boolean;
  count: number;
  icon?: ReactNode;
  label: string;
  onClick: () => void;
}) {
  return (
    <button className={active ? "active" : ""} onClick={onClick} type="button">
      {icon}
      <span>{label}</span>
      <strong>{count}</strong>
    </button>
  );
}

function ReviewDecisionTableRow({
  disabled = false,
  onAccept,
  onInspect,
  onKeepFtw,
  row,
  saving = false,
  savingLabel = "Saving",
  selected,
}: {
  disabled?: boolean;
  onAccept: () => void;
  onInspect: () => void;
  onKeepFtw: () => void;
  row: ReviewDecisionRow;
  saving?: boolean;
  savingLabel?: string;
  selected: boolean;
}) {
  const automaticNo = row.extractedField?.form_type === "SCHEDULE_A"
    && (row.extractedField.xml_tag === "InsFailProvideInfoInd"
      || fieldRuleKey(row.extractedField) === "schedule_a_part_iii_11_did_the_insurance_company_fail_to_provide_any_information_necessary_to_complete_schedule_a");
  const canEdit = Boolean(row.fieldId) && !automaticNo;
  const issueClass = row.failedByFtw ? "issue-ftw-rejected" : row.staged ? "issue-needs_decision" : `issue-${row.group.toLowerCase()}`;
  return (
    <tr data-field-id={row.fieldId || undefined} className={`${selected ? "selected" : ""} review-row-${row.group.toLowerCase()} ${row.failedByFtw ? "review-row-ftw-rejected" : ""}`}>
      <td data-label="Field">
        <strong>{row.label}</strong>
        <small>{row.formLabel} / {row.section}</small>
      </td>
      <td data-label="Extracted">{row.extracted || <span className="muted-value">Not found</span>}</td>
      <td data-label="Current FTW">{row.currentFtw || <span className="muted-value">No current value</span>}</td>
      <td data-label="Proposed To Send" className="proposed-cell">
        <button className="proposed-value-button" type="button" disabled={disabled || !canEdit} onClick={onInspect}>
          <span title={row.shortenedProposal ? "Shortened to the FT Williams field limit" : undefined}>
            {row.shortenedProposal || row.proposed || "No proposed value"}
          </span>
          {canEdit ? <Edit3 size={14} /> : null}
        </button>
        {!automaticNo ? <div className="decision-actions">
          {saving ? (
            <button type="button" disabled><InlineLoader label={savingLabel} /></button>
          ) : (
            <>
              {row.extracted ? (
                <button
                  className={!row.staged && row.proposed === row.extracted ? "active" : ""}
                  type="button"
                  disabled={disabled || !canEdit}
                  onClick={onAccept}
                >
                  Keep Extracted
                </button>
              ) : null}
              <button
                className={row.proposed === row.currentFtw && Boolean(row.currentFtw) ? "active" : ""}
                type="button"
                disabled={disabled || !canEdit || !row.currentFtw}
                onClick={onKeepFtw}
                title={!row.currentFtw ? "No current FT Williams value is available to keep." : "Keep the current FT Williams value."}
              >
                Keep Current
              </button>
            </>
          )}
        </div> : null}
      </td>
      <td data-label="Status">
        <span className={`review-issue-pill ${issueClass}`}>{row.statusLabel}</span>
        <small className={row.failedByFtw ? "ftw-row-error" : undefined}>{row.ftwFailureReason || row.issue}</small>
      </td>
    </tr>
  );
}

function FullFieldReviewDrawer({
  activeTab,
  contractTypeFilter,
  currentPage,
  disabled,
  displayRows,
  formFilter,
  onAccept,
  onClose,
  onInspect,
  onKeepFtw,
  onPageChange,
  onResetFilters,
  onRowsPerPageChange,
  onSearchChange,
  onTabChange,
  pagedRows,
  pageEnd,
  pageStart,
  priorityFilter,
  reviewRows,
  rowsPerPage,
  savingFieldId,
  search,
  sectionFilter,
  sectionOptions,
  selectedFieldId,
  setContractTypeFilter,
  setFormFilter,
  setPriorityFilter,
  setSectionFilter,
  setStatusFilter,
  statusFilter,
  totalFields,
  totalPages,
  willUpdateRows,
}: {
  activeTab: ReviewTab;
  contractTypeFilter: ContractTypeFilter;
  currentPage: number;
  disabled: boolean;
  displayRows: ReviewDecisionRow[];
  formFilter: FilterValue;
  onAccept: (row: ReviewDecisionRow) => void;
  onClose: () => void;
  onInspect: (row: ReviewDecisionRow) => void;
  onKeepFtw: (row: ReviewDecisionRow) => void;
  onPageChange: (page: number | ((page: number) => number)) => void;
  onResetFilters: () => void;
  onRowsPerPageChange: (rows: number) => void;
  onSearchChange: (value: string) => void;
  onTabChange: (tab: ReviewTab) => void;
  pagedRows: ReviewDecisionRow[];
  pageEnd: number;
  pageStart: number;
  priorityFilter: FilterValue;
  reviewRows: ReviewDecisionRow[];
  rowsPerPage: number;
  savingFieldId: string | null;
  search: string;
  sectionFilter: FilterValue;
  sectionOptions: string[];
  selectedFieldId: string | null;
  setContractTypeFilter: (value: ContractTypeFilter) => void;
  setFormFilter: (value: FilterValue) => void;
  setPriorityFilter: (value: FilterValue) => void;
  setSectionFilter: (value: FilterValue) => void;
  setStatusFilter: (value: FilterValue) => void;
  statusFilter: FilterValue;
  totalFields: number;
  totalPages: number;
  willUpdateRows: ReviewDecisionRow[];
}) {
  const drawerRef = useRef<HTMLElement | null>(null);
  const actionRequiredCount = reviewRows.filter(isDecisionTabRow).length;
  useDialogFocus(true, drawerRef, onClose);
  return (
    <div className="field-drawer-backdrop" role="presentation">
      <section ref={drawerRef} tabIndex={-1} className="field-drawer" role="dialog" aria-modal="true" aria-label="All fields review table">
        <header className="field-drawer-header">
          <div>
            <span className="eyebrow">Full Field Review</span>
            <h2>All fields prepared for FT Williams</h2>
            <p>Use filters, search, and pagination without crowding the main review page.</p>
          </div>
          <button className="button secondary" type="button" onClick={onClose}>
            <X size={16} /> Close
          </button>
        </header>

        <div className="approval-count-tabs drawer-tabs">
          <ReviewCountTab active={activeTab === "NEEDS_DECISION"} icon={<AlertTriangle size={15} />} label="Decisions Needed" count={actionRequiredCount} onClick={() => onTabChange("NEEDS_DECISION")} />
          <ReviewCountTab active={activeTab === "WILL_UPDATE"} label="Will Update FTW" count={willUpdateRows.length} onClick={() => onTabChange("WILL_UPDATE")} />
          <ReviewCountTab active={activeTab === "ALL"} icon={<ListChecks size={15} />} label="All Fields" count={reviewRows.length || totalFields} onClick={() => onTabChange("ALL")} />
        </div>

        <div className="field-drawer-controls">
          <label className="table-search">
            <Search size={16} />
            <input value={search} onChange={(event) => onSearchChange(event.target.value)} placeholder="Search fields..." />
          </label>
          <SelectFilter label="Form" value={formFilter} onChange={setFormFilter} options={["SCHEDULE_A", "FORM_5500"]} />
          <SelectFilter label="Contract" value={contractTypeFilter} onChange={(value) => setContractTypeFilter(value as ContractTypeFilter)} options={["EXPERIENCE_RATED", "NONEXPERIENCE_RATED", "NEEDS_REVIEW", "UNKNOWN"]} />
          <SelectFilter label="Status" value={statusFilter} onChange={setStatusFilter} options={["NEEDS_DECISION", "WILL_UPDATE", "SAME", "MISSING", "LOW_CONFIDENCE"]} />
          <SelectFilter label="Priority" value={priorityFilter} onChange={setPriorityFilter} options={["HIGH", "MEDIUM", "LOW"]} />
          <SelectFilter label="Section" value={sectionFilter} onChange={setSectionFilter} options={sectionOptions} />
          <button className="button secondary table-filter-button" onClick={onResetFilters}>
            <SlidersHorizontal size={16} /> Reset
          </button>
        </div>

        <div className="field-drawer-table">
          <table className="approval-decision-table">
            <thead>
              <tr>
                <th>Field</th>
                <th>Extracted</th>
                <th>Current FTW</th>
                <th>Proposed To Send</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {pagedRows.map((row) => (
                <ReviewDecisionTableRow
                  key={row.key}
                  row={row}
                  selected={row.fieldId === selectedFieldId}
                  onInspect={() => onInspect(row)}
                  onAccept={() => onAccept(row)}
                  onKeepFtw={() => onKeepFtw(row)}
                  disabled={disabled}
                  saving={savingFieldId === row.fieldId}
                />
              ))}
            </tbody>
          </table>
          {!displayRows.length ? (
            <div className="empty-state"><SearchX size={18} /> No fields match this view.</div>
          ) : null}
        </div>

        <footer className="field-table-footer drawer-footer">
          <span>Showing {pageStart}-{pageEnd} of {displayRows.length} fields</span>
          <div className="field-pagination">
            <label>
              Rows
              <select value={rowsPerPage} onChange={(event) => onRowsPerPageChange(Number(event.target.value))}>
                <option value={10}>10</option>
                <option value={15}>15</option>
                <option value={25}>25</option>
                <option value={50}>50</option>
              </select>
            </label>
            <button className="button secondary" disabled={currentPage === 1} onClick={() => onPageChange((page) => Math.max(1, page - 1))}>Previous</button>
            {paginationItems(currentPage, totalPages).map((item, index) => (
              item === "..." ? (
                <span key={`${item}-${index}`} className="pagination-ellipsis">...</span>
              ) : (
                <button
                  key={item}
                  className={`pagination-page ${item === currentPage ? "active" : ""}`}
                  onClick={() => onPageChange(item)}
                >
                  {item}
                </button>
              )
            ))}
            <button className="button secondary" disabled={currentPage === totalPages} onClick={() => onPageChange((page) => Math.min(totalPages, page + 1))}>Next</button>
          </div>
        </footer>
      </section>
    </div>
  );
}

function ClientErrorBanner({ error }: { error: ClientFacingError }) {
  const isWarning = error.severity === "warning";
  return (
    <section className={`client-error-banner ${isWarning ? "warning" : ""}`}>
      <div className="client-error-icon">
        <AlertTriangle size={20} />
      </div>
      <div>
        <div className="client-error-heading">
          <strong>{error.title}</strong>
          {error.source ? <span>{error.source}</span> : null}
        </div>
        <p>{error.message}</p>
        {error.reason ? <small>Reason: {error.reason}</small> : null}
        {error.next_action ? <small>Next step: {error.next_action}</small> : null}
        {error.code ? <small>Reference: {error.code}</small> : null}
        <RejectedFieldsList fields={error.rejected_fields || []} />
      </div>
    </section>
  );
}

function RejectedFieldsList({ fields }: { fields: ClientRejectedField[] }) {
  if (!fields.length) return null;
  return (
    <div className="ftw-rejected-fields">
      {fields.map((field, index) => (
        <div className="ftw-rejected-field-card" key={`${field.tag}-${field.field_id || index}`}>
          <div>
            <strong>{field.label || "FT Williams field"}</strong>
            <span>Needs correction</span>
          </div>
          {field.reason ? <small>{field.reason}</small> : null}
        </div>
      ))}
    </div>
  );
}

function FTWilliamsFailureBanner({
  busy,
  canRetry,
  error,
  review,
  onEditFields,
  onQueryCurrent,
  onRetry,
}: {
  busy: boolean;
  canRetry: boolean;
  error: ClientFacingError | null;
  review: FTWilliamsReview | null;
  onEditFields: () => void;
  onQueryCurrent: () => void;
  onRetry: () => void;
}) {
  const confirmed = review?.update_confirmed_count || 0;
  const remaining = review?.update_remaining_count || 0;
  const partial = confirmed > 0 && remaining > 0;
  const rejectedLabels = (error?.rejected_fields || []).map((field) => field.label).filter(Boolean);
  const message = confirmed
    ? `${confirmed} field${confirmed === 1 ? "" : "s"} updated; ${remaining} still need${remaining === 1 ? "s" : ""} correction.`
    : rejectedLabels.length
      ? `${rejectedLabels.join(", ")} ${rejectedLabels.length === 1 ? "needs" : "need"} correction before retrying.`
      : error?.message || "FT Williams could not verify the remaining update.";
  return (
    <section className={`ftw-failure-banner${partial ? " partial" : ""}`} role={partial ? "status" : "alert"}>
      <div className="ftw-failure-banner-icon">
        <AlertTriangle size={22} />
      </div>
      <div className="ftw-failure-banner-copy">
        <h2>{partial ? "FT Williams partially updated" : "FT Williams needs attention"}</h2>
        <p>{message}</p>
      </div>
      <div className="ftw-failure-banner-actions">
        <button className="button" type="button" disabled={busy || !canRetry} onClick={onRetry}>
          <ShieldCheck size={16} /> Retry Remaining
        </button>
        <button className="button secondary" type="button" disabled={busy} onClick={onQueryCurrent}>
          <Search size={16} /> Refresh FTW
        </button>
        <button className="button secondary" type="button" onClick={onEditFields}>
          <Edit3 size={16} /> Review Fields
        </button>
      </div>
    </section>
  );
}

function clientErrorFromRaw(message: string, source: string): ClientFacingError | null {
  const text = message.trim();
  const lower = text.toLowerCase();
  if (lower.includes("maximum of 5000000 ingested tokens") || lower.includes("subscription limits")) {
    return {
      title: "Extractor token limit reached",
      message: "GroundX rejected extraction because the monthly ingest token limit has been reached.",
      next_action: "Use a different GroundX bucket/key or upgrade/reset the GroundX quota, then retry extraction.",
      severity: "error",
      source,
      technical_details: text,
    };
  }
  if (lower.includes("getaddrinfo") || lower.includes("failed to resolve") || lower.includes("max retries exceeded")) {
    return {
      title: "External service connection failed",
      message: "The app could not reach one of the external services needed for this step.",
      next_action: "Check network access, service credentials, and retry the action.",
      severity: "error",
      source,
      technical_details: text,
    };
  }
  if (lower.includes("sharefile") && (lower.includes("webhook") || lower.includes("register"))) {
    return {
      title: "ShareFile upload event was not received",
      message: "The folder upload was not delivered to the backend webhook.",
      next_action: "Confirm the webhook is registered and online, then re-upload or run folder discovery.",
      severity: "warning",
      source,
      technical_details: text,
    };
  }
  return null;
}

function BringForwardConfirmationModal({
  busy,
  clientName,
  onClose,
  onConfirm,
  planName,
  planNumber,
  targetYear,
}: {
  busy: boolean;
  clientName: string;
  onClose: () => void;
  onConfirm: () => void;
  planName: string;
  planNumber: string;
  targetYear: string;
}) {
  const dialogRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, dialogRef, onClose);
  return (
    <div className="modal-backdrop approve-confirm-backdrop" role="presentation">
      <section ref={dialogRef} tabIndex={-1} className="approve-confirm-modal" role="dialog" aria-modal="true" aria-labelledby="bring-forward-confirm-title">
        <header className="approve-confirm-header">
          <div>
            <span className="eyebrow">Required confirmation</span>
            <h2 id="bring-forward-confirm-title">Confirm Bring Forward</h2>
            <p>The local agent will open only this FT Williams plan and bring prior-year data into the target year.</p>
          </div>
          <button className="icon-button" type="button" onClick={onClose} aria-label="Close Bring Forward confirmation"><X size={18} /></button>
        </header>
        <div className="approve-confirm-body">
          <div className="approve-confirm-stats">
            <ApprovalModalStat label="Client" value={clientName} tone="info" />
            <ApprovalModalStat label="Plan" value={planName} tone="info" />
            <ApprovalModalStat label="Plan number" value={planNumber} tone="info" />
            <ApprovalModalStat label="Target year" value={targetYear} tone="warn" />
          </div>
          <div className="approve-confirm-warning ready">
            <ShieldCheck size={18} />
            <span>
              <strong>Target-bound safety check</strong>
              <small>If the plan or year changes, this approval expires and confirmation is required again.</small>
            </span>
          </div>
        </div>
        <footer className="approve-confirm-actions">
          <button className="button secondary" type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="button" type="button" disabled={busy} onClick={onConfirm}>
            {busy ? <InlineLoader label="Starting Bring Forward" /> : <><ShieldCheck size={16} /> Confirm this plan and year</>}
          </button>
        </footer>
      </section>
    </div>
  );
}

function FTWilliamsSendConfirmationModal({
  brokerRowCount,
  brokerReplacementAvailable = false,
  busy,
  changedRows,
  onClose,
  onConfirm,
  onReviewFields,
  preservedScheduleARecordCount,
  scheduleARecordCount,
  scheduleAUpdateIncluded,
  unchangedScheduleARecords,
  warningCount,
  selectedFieldIds,
  includeBrokerUpdates,
  onToggleField,
  onToggleBrokers,
}: {
  brokerRowCount: number;
  brokerReplacementAvailable?: boolean;
  busy: boolean;
  changedRows: ReviewDecisionRow[];
  onClose: () => void;
  onConfirm: () => void;
  onReviewFields: () => void;
  preservedScheduleARecordCount: number;
  scheduleARecordCount: number;
  scheduleAUpdateIncluded: boolean;
  unchangedScheduleARecords: ScheduleAIdentitySummary[];
  warningCount: number;
  selectedFieldIds: string[];
  includeBrokerUpdates: boolean;
  onToggleField: (fieldId: string) => void;
  onToggleBrokers: (included: boolean) => void;
}) {
  const dialogRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, dialogRef, onClose);
  const selectedCount = changedRows.filter((row) => row.fieldId && selectedFieldIds.includes(row.fieldId)).length;
  const scheduleChangesSelected = includeBrokerUpdates || changedRows.some((row) => row.formLabel === "Schedule A" && row.fieldId && selectedFieldIds.includes(row.fieldId));
  return (
    <div className="modal-backdrop approve-confirm-backdrop" role="presentation">
      <section ref={dialogRef} tabIndex={-1} className="approve-confirm-modal ftw-send-confirm-modal" role="dialog" aria-modal="true" aria-labelledby="ftw-send-confirm-title">
        <header className="approve-confirm-header">
          <div>
            <span className="eyebrow">Final FT Williams check</span>
            <h2 id="ftw-send-confirm-title">Confirm the values to update</h2>
            <p>Select the changes to send. Other fields needing a decision stay unchanged and do not block these updates. Current FTW data is refreshed before sending.</p>
          </div>
          <button className="icon-button" type="button" onClick={onClose} aria-label="Close FT Williams confirmation"><X size={18} /></button>
        </header>

        <div className="approve-confirm-body">
          <div className="approve-confirm-stats">
            <ApprovalModalStat label="Review items (not send blockers)" value={warningCount} tone={warningCount ? "warn" : "ready"} />
            <ApprovalModalStat label="Selected fields" value={selectedCount} tone="ready" />
            <ApprovalModalStat label="Schedule A records included" value={scheduleChangesSelected ? scheduleARecordCount : 0} tone="info" />
            <ApprovalModalStat label="Existing records preserved" value={scheduleChangesSelected ? preservedScheduleARecordCount : "Unchanged"} tone="info" />
            <ApprovalModalStat label="Broker changes selected" value={includeBrokerUpdates ? brokerRowCount : 0} tone="info" />
          </div>

          <div className="approve-confirm-warning ready">
            <ShieldCheck size={18} />
            <span>
              <strong>Complete Schedule A protection is enabled.</strong>
              <small>The app retries delayed verification. It restores the pre-send snapshot only when read-back confirms a missing record or damaged broker-row set.</small>
            </span>
          </div>

          <ol className="ftw-send-safety-flow" aria-label="FT Williams update safety flow">
            <li><span>1</span><strong>Validate selection</strong><small>Only selected values and the FTW target are checked; unrelated review items remain unchanged.</small></li>
            <li><span>2</span><strong>Send</strong><small>The complete, identity-checked payload is sent once.</small></li>
            <li><span>3</span><strong>Accepted</strong><small>FT Williams accepted the update is recorded separately.</small></li>
            <li><span>4</span><strong>Verify</strong><small>Complete appears only after every saved value is read back.</small></li>
          </ol>
          {brokerRowCount > 0 || brokerReplacementAvailable ? (
            <label className="ftw-send-broker-selection">
              <input type="checkbox" checked={includeBrokerUpdates} disabled={busy} onChange={(event) => onToggleBrokers(event.target.checked)} />
              Include the verified broker-list replacement. Unchecked keeps current FTW brokers unchanged.
              {brokerReplacementAvailable && brokerRowCount === 0 ? " This verified empty list removes all brokers on the selected Schedule A." : ""}
            </label>
          ) : null}

          {unchangedScheduleARecords.length ? (
            <details className="ftw-preserved-records">
              <summary>Unchanged Schedule A records <span>{unchangedScheduleARecords.length} preserved</span></summary>
              <div>
                {unchangedScheduleARecords.map((record) => (
                  <article key={`${record.sequence}-${record.contract}-${record.carrier}`}>
                    <strong>{record.carrier}</strong>
                    <small>Sequence {record.sequence} · EIN {record.carrierEin} · Policy {record.contract}</small>
                  </article>
                ))}
              </div>
            </details>
          ) : null}

          <div className="approve-confirm-table-wrap">
            <div className="approve-confirm-table-head">
              <strong>Values that will change</strong>
              <span>{selectedCount} selected / {changedRows.length} available</span>
            </div>
            <table className="approve-confirm-table">
              <thead><tr><th>Select / Field</th><th>Current FTW</th><th>New value</th><th>Status</th></tr></thead>
              <tbody>
                {changedRows.map((row) => (
                  <tr key={row.key}>
                    <td data-label="Select / Field"><label><input type="checkbox" aria-label={`Send ${row.label}`} checked={Boolean(row.fieldId && selectedFieldIds.includes(row.fieldId))} disabled={busy || !row.fieldId} onChange={() => row.fieldId && onToggleField(row.fieldId)} /> <strong>{row.label}</strong></label><small>{row.formLabel} / {row.section}</small></td>
                    <td data-label="Current FTW">{row.currentFtw || <span className="muted-value">Blank</span>}</td>
                    <td data-label="New value">{row.shortenedProposal || row.proposed || <span className="muted-value">Blank</span>}</td>
                    <td data-label="Status"><span className="review-issue-pill issue-will_update">{row.fieldId && selectedFieldIds.includes(row.fieldId) ? "Selected" : "Keep current"}</span></td>
                  </tr>
                ))}
                {!changedRows.length ? <tr><td colSpan={4}>{scheduleAUpdateIncluded ? "Schedule A or broker-row changes are prepared." : "No field changes are currently prepared."}</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>

        <footer className="approve-confirm-actions">
          <button className="button secondary" type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="button secondary" type="button" disabled={busy} onClick={onReviewFields}><Eye size={16} /> Review fields</button>
          <button className="button" type="button" disabled={busy} onClick={onConfirm}>
            {busy ? <InlineLoader label="Sending to FT Williams" /> : <><ShieldCheck size={16} /> Send and verify</>}
          </button>
        </footer>
      </section>
    </div>
  );
}

function NewScheduleAConfirmation({
  busy,
  identity,
  identityReady,
  onCancel,
  onConfirm,
  preservedScheduleCount,
}: {
  busy: boolean;
  identity: { carrier: string; carrierEin: string; naic: string; contract: string };
  identityReady: boolean;
  onCancel: () => void;
  onConfirm: () => void;
  preservedScheduleCount: number;
}) {
  return (
    <section className="workflow-new-schedule-confirmation" aria-label="Confirm new Schedule A">
      <header>
        <span><Plus aria-hidden="true" size={17} /></span>
        <div><small>New FT Williams record</small><strong>Create new Schedule A</strong></div>
      </header>
      <p>No existing record will be selected or overwritten. The Schedule A will be created only when its selected changes are sent.</p>
      <div className="workflow-new-schedule-identity">
        <span><small>Carrier</small><strong>{identity.carrier || "Required"}</strong></span>
        <span><small>Carrier EIN</small><strong>{identity.carrierEin || "Required"}</strong></span>
        <span><small>NAIC</small><strong>{identity.naic || "Required"}</strong></span>
        <span><small>Contract</small><strong>{identity.contract || "Required"}</strong></span>
      </div>
      <div className="workflow-new-schedule-preservation">
        <ShieldCheck aria-hidden="true" size={17} />
        <span><strong>Existing Schedule A records stay unchanged</strong><small>{preservedScheduleCount} existing record{preservedScheduleCount === 1 ? "" : "s"} will be preserved and verified after sending.</small></span>
      </div>
      {!identityReady ? <p className="workflow-new-schedule-error"><AlertTriangle size={14} /> Complete the carrier, EIN, NAIC, and contract fields before creating a new Schedule A.</p> : null}
      <div className="workflow-dialog-actions">
        <button className="button secondary" type="button" disabled={busy} onClick={onCancel}>Cancel</button>
        <button className="button" type="button" disabled={busy || !identityReady} onClick={onConfirm}><Plus size={15} /> Use as new Schedule A</button>
      </div>
    </section>
  );
}


function ApprovalModalStat({ label, tone, value }: { label: string; tone: "danger" | "info" | "ready" | "warn"; value: ReactNode }) {
  return (
    <div className={`approve-confirm-stat stat-${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function ReadinessStep({
  active,
  detail,
  done,
  failed,
  label,
  locked,
}: {
  active?: boolean;
  detail: string;
  done: boolean;
  failed?: boolean;
  label: string;
  locked?: boolean;
}) {
  return (
    <div className={`readiness-step ${done ? "done" : ""} ${active ? "active" : ""} ${failed ? "failed" : ""} ${locked ? "locked" : ""}`}>
      <span>{done ? <Check size={14} /> : failed ? <X size={14} /> : locked ? <Ban size={14} /> : <AlertTriangle size={14} />}</span>
      <div>
        <strong>{label}</strong>
        <small>{detail}</small>
      </div>
    </div>
  );
}

function ScheduleAWorksheetSummaryPanel({ summaries }: { summaries: ScheduleAWorksheetSummary[] }) {
  if (!summaries.length) return null;
  return (
    <section className="schedule-a-source-panel card">
      <div className="schedule-a-source-head">
        <PanelHeading icon={<FileText size={16} />} title="Worksheet source summary" />
        <span>{summaries.length} source{summaries.length === 1 ? "" : "s"}</span>
      </div>
      <div className="schedule-a-source-grid">
        {summaries.map((summary, index) => (
          <div className="schedule-a-source-block" key={`${summary.source}-${summary.account_number || index}`}>
            <div className="schedule-a-source-meta">
              <strong>{summary.source || "Schedule A worksheet"}</strong>
              <span>{[summary.coverage, summary.account_number, summary.period_begin && summary.period_end ? `${summary.period_begin} - ${summary.period_end}` : null].filter(Boolean).join(" / ")}</span>
              <small>{[summary.carrier_name, summary.ein, summary.naic_code ? `NAIC ${summary.naic_code}` : null].filter(Boolean).join(" | ")}</small>
            </div>
            <dl>
              {(summary.values || []).map((item) => (
                <div key={`${item.label}-${item.coverage || ""}-${item.source || ""}`}>
                  <dt>{item.label}</dt>
                  <dd>{item.value}</dd>
                </div>
              ))}
            </dl>
            {summary.benefit_rows?.length ? (
              <div className="schedule-a-source-table-wrap">
                <table className="schedule-a-source-table">
                  <thead>
                    <tr>
                      <th>Benefit</th>
                      <th>Persons</th>
                      <th>Premium</th>
                      <th>Page</th>
                    </tr>
                  </thead>
                  <tbody>
                    {summary.benefit_rows.map((row, rowIndex) => (
                      <tr key={`${row.benefit_type}-${row.source_page || rowIndex}`}>
                        <td>{row.benefit_type}</td>
                        <td>{row.persons_covered || "-"}</td>
                        <td>{row.premium || "-"}</td>
                        <td>{row.source_page || "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </div>
        ))}
      </div>
    </section>
  );
}

function PlanYearConflictPanel({
  busy,
  conflict,
  onResolve,
}: {
  busy: boolean;
  conflict: NonNullable<FTWilliamsReview["plan_year_conflict"]>;
  onResolve: (resolution: "USE_WORKSHEET" | "KEEP_FTW") => void;
}) {
  const worksheetDates = `${conflict.worksheet_begin || "Missing"} – ${conflict.worksheet_end || "Missing"}`;
  const ftwFormDates = `${conflict.ftw_form_begin || "Missing"} – ${conflict.ftw_form_end || "Missing"}`;
  const ftwScheduleDates = `${conflict.ftw_schedule_a_begin || "Missing"} – ${conflict.ftw_schedule_a_end || "Missing"}`;
  return (
    <section className="plan-year-conflict-panel" id="plan-year-conflict" aria-label="Plan year conflict">
      <div className="plan-year-conflict-copy">
        <AlertTriangle size={18} />
        <div>
          <strong>Confirm the plan year before sending date changes</strong>
          <p>The selected dates will be applied together to Form 5500 and every attached Schedule A.</p>
        </div>
      </div>
      <dl className="plan-year-conflict-values">
        <div><dt>Plan worksheet</dt><dd>{worksheetDates}</dd></div>
        <div><dt>FT Williams Form 5500</dt><dd>{ftwFormDates}</dd></div>
        <div><dt>FT Williams Schedule A</dt><dd>{ftwScheduleDates}</dd></div>
      </dl>
      <div className="plan-year-conflict-actions">
        <button className="button primary" type="button" disabled={busy} onClick={() => onResolve("USE_WORKSHEET")}>
          Use worksheet dates
        </button>
        <button className="button secondary" type="button" disabled={busy} onClick={() => onResolve("KEEP_FTW")}>
          Keep FT Williams dates
        </button>
      </div>
    </section>
  );
}

function brokerRowValidationIssues(row: ScheduleABrokerRow, includeSourceReview = true): string[] {
  const issues: string[] = [];
  if (includeSourceReview) {
    issues.push(...(row.validation_results || []).filter((result) => result.status === "ERROR")
      .map((result) => result.reason || `Source validation needs review (${result.validator}).`));
    if (row.decision === "REVIEW_REQUIRED" && !issues.length) {
      issues.push("The source broker information needs review. Confirm the supporting source before continuing.");
    }
  }
  if (!String(row.name || "").trim()) issues.push("Broker / person is required.");
  const organizationCode = String(row.organization_code || "3").trim() || "3";
  if (!/^0?\d$/.test(organizationCode)) issues.push("Organization code must be from 0 to 9.");
  const moneyPattern = /^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$/;
  for (const [label, value] of [["Commission", row.commission_total], ["Fees", row.fee_total]] as const) {
    if (String(value || "").trim() && !moneyPattern.test(String(value).trim().replace("$", ""))) {
      issues.push(`${label} must be a number with at most 2 decimal places.`);
    }
  }
  if (String(row.state || "").trim() && !/^[A-Za-z]{2}$/.test(String(row.state).trim())) {
    issues.push("State must be a two-letter code.");
  }
  const city = String(row.city || "").trim();
  if (
    city
    && (
      /\b(?:ADDRESS(?:\s+LINE\s+[12])?|CITY|STATE|ST|ZIP(?:\s+CODE)?)\s*:/i.test(city)
      || /\b\d{5}(?:-\d{4})?\b/.test(city)
      || /,\s*[A-Z]{2}(?:\s|$)/i.test(city)
    )
  ) {
    issues.push("City contains street, state, or ZIP data. Enter only the city here, then use the State and ZIP code fields.");
  }
  for (const [label, value] of [["Address line 1", row.address_line_1], ["Address line 2", row.address_line_2]] as const) {
    if (/\b(?:CITY|STATE|ST|ZIP(?:\s+CODE)?)\s*:/i.test(String(value || ""))) {
      issues.push(`${label} contains city, state, or ZIP labels. Move each value to its matching field.`);
    }
  }
  if (String(row.zip_code || "").trim()) {
    if (!/^\d{5}(?:-?\d{4})?$/.test(String(row.zip_code).trim())) issues.push("ZIP code must contain 5 or 9 digits.");
  }
  return issues;
}

function ScheduleABrokerRowsPanel(props: {
  busy: boolean;
  currentRows: Record<string, unknown>[];
  roster?: ScheduleABrokerRosterReview | null;
  onSaveRows: (rows: ScheduleABrokerRow[], action: "edited" | "excluded", editedIndex?: number) => Promise<boolean>;
  onSaveReview: (rows: ScheduleABrokerRow[], review: BrokerRosterReviewRequest) => Promise<boolean>;
  onRefreshReview: () => Promise<FTWilliamsReview>;
  onSaveIdentityReview?: (request: BrokerIdentityReviewRequest) => Promise<FTWilliamsReview | null>;
  onReviewDestination?: () => void;
  rows: ScheduleABrokerRow[];
}) {
  return <BrokerRosterPanel {...props} />;
}

function BrokerMatchDecision({
  busy,
  choices,
  match,
  onConfirm,
}: {
  busy: boolean;
  choices: BrokerMatchChoice[];
  match: ScheduleABrokerMatch;
  onConfirm: (extractedIndex: number, ftwIndex?: number, createNew?: boolean) => void;
}) {
  const candidates = choices.length ? choices : (match.candidate_ftw_indexes || []).map((index) => ({ index, label: `FT Williams row ${index + 1}` }));
  const [selected, setSelected] = useState(match.ftw_index?.toString() ?? candidates[0]?.index.toString() ?? "");
  return (
    <div className="broker-match-decision">
      {candidates.length ? (
        <>
          <select value={selected} onChange={(event) => setSelected(event.target.value)} disabled={busy} aria-label="FT Williams broker row">
            {candidates.map(({ index, label }) => <option key={index} value={index}>{label}</option>)}
          </select>
          <button className="button secondary" type="button" disabled={busy || selected === ""} onClick={() => onConfirm(match.extracted_index, Number(selected), false)}>Match row</button>
        </>
      ) : null}
      <button className="button secondary" type="button" disabled={busy} onClick={() => onConfirm(match.extracted_index, undefined, true)}>Add as new</button>
    </div>
  );
}

function formatBrokerAddress(row: ScheduleABrokerRow) {
  return [
    row.address_line_1,
    row.address_line_2,
    [row.city, row.state].filter(Boolean).join(", "),
    row.zip_code,
  ]
    .filter(Boolean)
    .join(" ");
}

function organizationCodeLabel(value?: string | null) {
  const normalized = String(value || "").replace(/^0+(?=\d)/, "");
  const option = FTW_ORGANIZATION_CODE_OPTIONS.find((candidate) => candidate.value === normalized);
  return option ? `${option.value} — ${option.label}` : "Not selected";
}

function formatBrokerPurpose(row: ScheduleABrokerRow) {
  const nonzero = (value?: string | null) => {
    const text = String(value ?? "").trim().replace(/[$,\s]/g, "").replace(/^\((.*)\)$/, "-$1");
    return /^-?\d+(?:\.\d+)?$/.test(text) ? /[1-9]/.test(text) : null;
  };
  const commission = nonzero(row.commission_total);
  const fees = nonzero(row.fee_total);
  if (commission === null || fees === null || row.validation_results?.some((v) =>
    v.validator === "payment_classification_ambiguity" && v.status === "ERROR")) return "Unclassified";
  if (commission && fees) return "COMMISSIONS AND FEES";
  return commission ? "COMMISSIONS" : fees ? "FEES" : "COMMISSION";
}

function FTWilliamsComparisonPanel({
  busy,
  canSendUpdate,
  onPreparePreview,
  onQueryCurrent,
  onSaveManualMatch,
  onSelectScheduleMatch,
  onSendUpdate,
  review,
  sendBusy,
}: {
  busy: boolean;
  canSendUpdate: boolean;
  onPreparePreview: () => void;
  onQueryCurrent: () => void;
  onSaveManualMatch: (payload: {
    customer_id?: string;
    plan_id?: string;
    ftw_customer_id?: string;
    ftw_plan_id?: string;
    ftw_browser_customer_id?: string;
    ftw_browser_plan_id?: string;
    ftw_plan_url?: string;
    year?: string;
  }) => void;
  onSelectScheduleMatch: (payload: {
    ftw_seq_no?: string;
    carrier?: string;
    carrier_ein?: string;
    contract?: string;
    create_new?: boolean;
    schedule_desc?: string;
  }) => void;
  onSendUpdate: () => void;
  review: FTWilliamsReview | null;
  sendBusy: boolean;
}) {
  const changedFields = review?.fields.filter((field) => field.changed && field.update_included) ?? [];
  const lookup = review?.plan_lookup || null;
  const clientError = review?.active_failure_client_error || review?.client_error || null;
  const rawError = review?.active_failure_reason || review?.error_message || lookup?.error_message || null;
  const scheduleMatch = formatScheduleAMatch(review?.schedule_a_match);
  const currentQueryYear = formatCurrentQueryYear(review);
  const scheduleCandidates = review?.schedule_a_candidates ?? [];
  const updateSent = isVerifiedFTWilliamsUpdate(review);
  const updateFailed = Boolean(review?.active_failure || review?.status === "UPDATE_FAILED" || review?.status === "UPDATE_UNKNOWN");
  const [manualMatch, setManualMatch] = useState({
    customer_id: "",
    plan_id: "",
    ftw_customer_id: "",
    ftw_plan_id: "",
    ftw_browser_customer_id: "",
    ftw_browser_plan_id: "",
    ftw_plan_url: "",
    year: "",
  });
  const [scheduleSelection, setScheduleSelection] = useState({
    ftw_seq_no: "",
    carrier: "",
    carrier_ein: "",
    contract: "",
  });

  useEffect(() => {
    const identity = lookup?.matched_identity || {};
    setManualMatch({
      customer_id: textValue(identity.customer_id) || textValue(review?.customer_id),
      plan_id: textValue(identity.plan_id) || textValue(review?.plan_id),
      ftw_customer_id: textValue(identity.ftw_customer_id) || textValue(review?.ftw_customer_id),
      ftw_plan_id: textValue(identity.ftw_plan_id) || textValue(review?.ftw_plan_id),
      ftw_browser_customer_id: textValue(review?.ftw_browser_customer_id),
      ftw_browser_plan_id: textValue(review?.ftw_browser_plan_id),
      ftw_plan_url: "",
      year: textValue(lookup?.year) || textValue(review?.year),
    });
    setScheduleSelection({
      ftw_seq_no: textValue(review?.schedule_a_match?.ftw_seq_no) || textValue(review?.ftw_seq_no),
      carrier: textValue(review?.schedule_a_match?.carrier),
      carrier_ein: textValue(review?.schedule_a_match?.carrier_ein),
      contract: textValue(review?.schedule_a_match?.contract),
    });
  }, [lookup?.matched_identity, lookup?.year, review?.customer_id, review?.ftw_browser_customer_id, review?.ftw_browser_plan_id, review?.ftw_customer_id, review?.ftw_plan_id, review?.ftw_seq_no, review?.id, review?.plan_id, review?.schedule_a_match, review?.updated_at, review?.year]);

  function submitManualMatch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSaveManualMatch(cleanPayload(manualMatch));
  }

  function submitScheduleMatch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!scheduleSelection.ftw_seq_no.trim()) return;
    const payload = cleanPayload(scheduleSelection);
    onSelectScheduleMatch({
      ftw_seq_no: scheduleSelection.ftw_seq_no.trim(),
      carrier: payload.carrier,
      carrier_ein: payload.carrier_ein,
      contract: payload.contract,
    });
  }

  function applyScheduleCandidate(candidate: Record<string, unknown>) {
    const nextSelection = {
      ftw_seq_no: textValue(candidate.ftw_seq_no),
      carrier: textValue(candidate.carrier),
      carrier_ein: textValue(candidate.carrier_ein),
      contract: textValue(candidate.contract),
    };
    setScheduleSelection(nextSelection);
    if (!nextSelection.ftw_seq_no.trim() || busy) return;
    onSelectScheduleMatch({
      ftw_seq_no: nextSelection.ftw_seq_no.trim(),
      carrier: nextSelection.carrier || undefined,
      carrier_ein: nextSelection.carrier_ein || undefined,
      contract: nextSelection.contract || undefined,
    });
  }

  function addUploadedScheduleAsNew() {
    if (busy) return;
    onSelectScheduleMatch({
      carrier: scheduleSelection.carrier || undefined,
      carrier_ein: scheduleSelection.carrier_ein || undefined,
      contract: scheduleSelection.contract || undefined,
      create_new: true,
    });
  }

  return (
    <details className="review-xml card ftw-technical-panel">
      <summary>
        <span><ChevronDown size={16} /> FT Williams details and fallback controls</span>
        <em>{changedFields.length} update field{changedFields.length === 1 ? "" : "s"} prepared</em>
      </summary>
      <div className="ftw-technical-content">
        <div className="ftw-comparison-head">
          <div>
            <span className="eyebrow">FT Williams Status</span>
            <h2>Current data and match controls</h2>
            <p>
              {review?.current_query_success
                ? `${changedFields.length} proposed field${changedFields.length === 1 ? "" : "s"} differ from current FT Williams data.`
                : "Query FT Williams current data before sending selected changes."}
            </p>
          </div>
          <div className="ftw-comparison-actions">
            <span className={`field-status ${review?.current_query_success ? "status-matched" : "status-low_confidence"}`}>
              {review?.status?.replaceAll("_", " ") || "Not prepared"}
            </span>
            <button className="button secondary" type="button" disabled={busy} onClick={onPreparePreview}>
              <RefreshCw size={16} /> Preview
            </button>
            <button className="button" type="button" disabled={busy} onClick={onQueryCurrent}>
              <Search size={16} /> Query FTW Current
            </button>
            <button className="button" type="button" disabled={busy || !canSendUpdate} onClick={onSendUpdate}>
              <ShieldCheck size={16} /> {sendBusy ? "Sending..." : "Send Approved XML"}
            </button>
          </div>
        </div>

        {updateSent || updateFailed ? (
          <div className={`ftw-update-result ${updateSent ? "success" : "error"}`}>
            {updateSent ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
            <span>
              <strong>{updateSent ? "FT Williams update completed" : "Last FT Williams update failed"}</strong>
              <small>
                {updateSent
                  ? `Approved data was sent and verified in FT Williams${review?.updated_at ? ` on ${formatDate(review.updated_at)}` : ""}.`
                  : `Review the error details and retry${review?.updated_at ? ` after ${formatDate(review.updated_at)}` : ""}.`}
              </small>
            </span>
          </div>
        ) : null}

        {clientError || rawError ? (
          <div className="ftw-warning">
            <AlertTriangle size={17} />
            <span>
              <strong>{clientError?.title || "FT Williams action needs attention"}</strong>
              <small>{clientError?.message || rawError}</small>
              {clientError?.next_action ? <small>Next step: {clientError.next_action}</small> : null}
              <FTWilliamsDiagnostic
                errorCode={clientError?.code}
                editCheckIssues={
                  review?.edit_check_final_issues?.length
                    ? review.edit_check_final_issues
                    : review?.edit_check_baseline_issues
                }
                message={rawError}
                operations={review?.update_diagnostics}
                technicalDetails={clientError?.technical_details}
              />
            </span>
          </div>
        ) : null}

        <div className="ftw-meta-grid">
          <FTWMeta label="Plan Lookup" value={lookup ? formatFtwLookupStatus(lookup.status) : "Not prepared"} />
          <FTWMeta
            label="Extracted EIN / PN"
            value={lookup?.company_employer_id && lookup?.plan_number ? `${lookup.company_employer_id} / ${lookup.plan_number}` : "Pending"}
          />
          <FTWMeta label="Lookup Year" value={lookup?.year || review?.year || "Pending"} />
          <FTWMeta label="Current Query Year" value={currentQueryYear} />
          <FTWMeta label="Lookup Matches" value={String(lookup?.matches?.length ?? 0)} />
          <FTWMeta label="Configured" value={review?.configured ? "Yes" : "No"} />
          <FTWMeta label="Current Query" value={review?.current_query_success ? "Successful" : review?.current_query_sent ? "Attempted" : "Not sent"} />
          <FTWMeta label="Customer / Plan" value={review?.customer_id && review?.plan_id ? `${review.customer_id} / ${review.plan_id}` : "Pending"} />
          <FTWMeta label="FTW IDs" value={review?.ftw_customer_id && review?.ftw_plan_id ? `${review.ftw_customer_id} / ${review.ftw_plan_id}` : "Pending"} />
          <FTWMeta label="Browser IDs" value={review?.ftw_browser_customer_id && review?.ftw_browser_plan_id ? `${review.ftw_browser_customer_id} / ${review.ftw_browser_plan_id}` : "Pending"} />
          <FTWMeta label="Plan Registry" value={review?.browser_mapping_confirmed ? "Confirmed" : "One-time mapping needed"} />
          <FTWMeta label="Schedule A Match" value={scheduleMatch} />
        </div>

        <div className="ftw-fallback-grid">
          <form className="ftw-fallback-form" id="ftw-plan-match-form" onSubmit={submitManualMatch}>
            <h3>Plan Match</h3>
            <div className="ftw-fallback-inputs">
              <label>
                <span>CustomerID</span>
                <input className="input" value={manualMatch.customer_id} onChange={(event) => setManualMatch((value) => ({ ...value, customer_id: event.target.value }))} />
              </label>
              <label>
                <span>PlanID</span>
                <input className="input" value={manualMatch.plan_id} onChange={(event) => setManualMatch((value) => ({ ...value, plan_id: event.target.value }))} />
              </label>
              <label>
                <span>FTWCustomerID</span>
                <input className="input" value={manualMatch.ftw_customer_id} onChange={(event) => setManualMatch((value) => ({ ...value, ftw_customer_id: event.target.value }))} />
              </label>
              <label>
                <span>FTWPlanID</span>
                <input className="input" value={manualMatch.ftw_plan_id} onChange={(event) => setManualMatch((value) => ({ ...value, ftw_plan_id: event.target.value }))} />
              </label>
              <label>
                <span>Browser Customer ID</span>
                <input className="input" value={manualMatch.ftw_browser_customer_id} onChange={(event) => setManualMatch((value) => ({ ...value, ftw_browser_customer_id: event.target.value }))} />
              </label>
              <label>
                <span>Browser Plan ID</span>
                <input className="input" value={manualMatch.ftw_browser_plan_id} onChange={(event) => setManualMatch((value) => ({ ...value, ftw_browser_plan_id: event.target.value }))} />
              </label>
              <label className="ftw-plan-url-field">
                <span>FT Williams Plan URL</span>
                <input
                  className="input"
                  value={manualMatch.ftw_plan_url}
                  placeholder="Paste the exact FT Williams plan page URL"
                  onChange={(event) => setManualMatch((value) => ({ ...value, ftw_plan_url: event.target.value }))}
                />
              </label>
              <label>
                <span>Year</span>
                <input className="input" value={manualMatch.year} onChange={(event) => setManualMatch((value) => ({ ...value, year: event.target.value }))} />
              </label>
            </div>
            <button className="button secondary" type="submit" disabled={busy}>
              <CheckCircle2 size={16} /> Save FTW Match
            </button>
          </form>

          <form className="ftw-fallback-form" onSubmit={submitScheduleMatch}>
            <h3>Schedule A Match</h3>
            <div className="ftw-fallback-inputs">
              <label>
                <span>FTWSeqNo</span>
                <input className="input" value={scheduleSelection.ftw_seq_no} onChange={(event) => setScheduleSelection((value) => ({ ...value, ftw_seq_no: event.target.value }))} />
              </label>
              <label>
                <span>Carrier</span>
                <input className="input" value={scheduleSelection.carrier} onChange={(event) => setScheduleSelection((value) => ({ ...value, carrier: event.target.value }))} />
              </label>
              <label>
                <span>Carrier EIN</span>
                <input className="input" value={scheduleSelection.carrier_ein} onChange={(event) => setScheduleSelection((value) => ({ ...value, carrier_ein: event.target.value }))} />
              </label>
              <label>
                <span>Contract</span>
                <input className="input" value={scheduleSelection.contract} onChange={(event) => setScheduleSelection((value) => ({ ...value, contract: event.target.value }))} />
              </label>
            </div>
            <button className="button secondary" type="submit" disabled={busy || !scheduleSelection.ftw_seq_no.trim()}>
              <CheckCircle2 size={16} /> Select Schedule A
            </button>
            <button className="button secondary" type="button" disabled={busy || !review?.current_query_success} onClick={addUploadedScheduleAsNew}>
              <Plus size={16} /> Add as New Schedule A
            </button>
          </form>
        </div>

        {scheduleCandidates.length ? (
          <div className="ftw-schedule-candidates">
            <div className="ftw-schedule-candidates-head">
              <div>
                <h3>FTW Schedule A Candidates</h3>
                <p>Select the FTW schedule that matches the uploaded Schedule A.</p>
              </div>
            </div>
            <div className="ftw-schedule-candidate-list">
              {scheduleCandidates.map((candidate) => {
                const seq = textValue(candidate.ftw_seq_no);
                const selected = seq && seq === scheduleSelection.ftw_seq_no.trim();
                const description = textValue(candidate.description);
                const score = textValue(candidate.score);
                const hasCurrentData = Boolean(candidate.has_current_data);
                const planYearBegin = textValue(candidate.plan_year_begin);
                const planYearEnd = textValue(candidate.plan_year_end);
                return (
                  <button
                    key={seq || JSON.stringify(candidate)}
                    className={`ftw-schedule-candidate ${selected ? "selected" : ""}`}
                    type="button"
                    disabled={busy}
                    onClick={() => applyScheduleCandidate(candidate)}
                  >
                    <strong>{seq ? `Seq ${seq}` : "Candidate"}{description ? ` / ${description}` : ""}</strong>
                    <span>{textValue(candidate.carrier) || "Carrier unavailable"}</span>
                    <small>{textValue(candidate.contract) ? `Contract ${textValue(candidate.contract)}` : "No contract"}</small>
                    {planYearBegin || planYearEnd ? <small>{[planYearBegin, planYearEnd].filter(Boolean).join(" - ")}</small> : null}
                    <em className={hasCurrentData ? "candidate-data-ready" : "candidate-data-weak"}>
                      {hasCurrentData ? `Current data loaded${score ? ` / score ${score}` : ""}` : "Details unavailable. Select only if this is the FTW schedule shown in FT Williams."}
                    </em>
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}
      </div>
    </details>
  );
}

function textValue(value: unknown) {
  if (typeof value === "string" || typeof value === "number") return String(value);
  return "";
}

function cleanPayload<T extends Record<string, string>>(payload: T): Partial<T> {
  return Object.fromEntries(
    Object.entries(payload)
      .map(([key, value]) => [key, value.trim()])
      .filter(([, value]) => value),
  ) as Partial<T>;
}

function formatScheduleAMatch(match?: Record<string, unknown> | null) {
  if (!match) return "Pending";
  const isNew = Boolean(match.create_new);
  const seq = typeof match.ftw_seq_no === "string" || typeof match.ftw_seq_no === "number" ? String(match.ftw_seq_no) : "";
  const carrier = typeof match.carrier === "string" ? match.carrier : "";
  const contract = typeof match.contract === "string" ? match.contract : "";
  const desc = typeof match.schedule_desc === "string" ? match.schedule_desc : "";
  const parts = [isNew ? "New Schedule A" : seq ? `Seq ${seq}` : "", desc, carrier, contract ? `Contract ${contract}` : ""].filter(Boolean);
  return parts.length ? parts.join(" / ") : "Matched";
}

function scheduleACreationIdentity(review: FTWilliamsReview | null) {
  const byRule = new Map(
    (review?.fields || [])
      .filter((field) => field.rule_key)
      .map((field) => [field.rule_key, field.proposed_value || field.extracted_value || ""]),
  );
  return {
    carrier: byRule.get("schedule_a_part_i_1a_name_of_insurance_company") || "",
    carrierEin: byRule.get("schedule_a_part_i_1b_insurance_carrier_ein") || "",
    naic: byRule.get("schedule_a_part_i_1c_naic_code") || "",
    contract: byRule.get("schedule_a_part_i_1d_contract_policy_number") || "",
  };
}

function formatFtwLookupStatus(status: string) {
  if (!status) return "Not prepared";
  return status.replaceAll("_", " ").toLowerCase().replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatCurrentQueryYear(review: FTWilliamsReview | null) {
  const comparisonYear = textValue(review?.comparison_year);
  if (!comparisonYear) return "Pending";
  return comparisonYear;
}

function FTWMeta({ label, value }: { label: string; value: string }) {
  return (
    <div className="ftw-meta">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}

function buildReviewDecisionRows(
  fields: ExtractedField[],
  review: FTWilliamsReview | null,
  contractType: ScheduleAContractType,
  includeExcluded: boolean,
  _hideStructuredBrokerFields = true,
): ReviewDecisionRow[] {
  const fieldById = new Map(fields.map((field) => [field.id, field]));
  const usedFieldIds = new Set<string>();
  const rows: ReviewDecisionRow[] = [];

  (review?.fields ?? []).forEach((comparison, index) => {
    if (isRetiredReviewField(comparison)) return;
    if (isStructuredBrokerSummaryRule(comparison.rule_key)) return;
    const extractedField = comparison.field_id ? fieldById.get(comparison.field_id) : undefined;
    if (!includeExcluded && !comparisonAllowedForContractType(comparison, extractedField, contractType)) return;
    if (comparison.field_id) usedFieldIds.add(comparison.field_id);
    rows.push(rowFromComparison(comparison, extractedField, index, rejectedFieldForComparison(comparison, review)));
  });

  fields.forEach((field) => {
    if (isStructuredBrokerSummaryRule(fieldRuleKey(field))) return;
    if (!includeExcluded && !fieldAllowedForContractType(field, contractType)) return;
    if (field.id && usedFieldIds.has(field.id)) return;
    if (field.status === "MATCHED" || field.status === "EDITED") return;
    rows.push(rowFromExtractedField(field));
  });

  return rows.sort(compareReviewRows);
}

function isStructuredBrokerSummaryRule(ruleKey?: string | null) {
  return STRUCTURED_BROKER_SUMMARY_RULES.has(String(ruleKey || ""));
}

function isRetiredReviewField(field: ExtractedField | FTWilliamsComparisonField) {
  const keyedField = field as ExtractedField & {
    mapped_rule_key?: string | null;
    rule_key?: string | null;
  };
  const ruleKey = keyedField.rule_key || keyedField.mapped_rule_key;
  if (isStructuredBrokerSummaryRule(ruleKey)) return true;
  if (ruleKey && RETIRED_REVIEW_RULE_KEYS.has(ruleKey)) return true;

  const labels = "source_field_name" in field
    ? [field.source_field_name, field.mapped_label]
    : [field.label];
  return labels.some((label) =>
    /^\s*(?:2a\.\s*)?Plan Administrator Name\s*$/i.test(String(label || ""))
    || /^\s*(?:6\.\s*)?Plan is a welfare plan\??\s*$/i.test(String(label || "")),
  );
}

function mergeFieldDecisionReview(
  current: FTWilliamsReview | null | undefined,
  updated: FTWilliamsReview | null | undefined,
  fieldId: string,
): FTWilliamsReview | null {
  if (!updated) return current ?? null;
  if (!current) return updated;

  const replacement = updated.fields.find((field) => field.field_id === fieldId);
  if (!replacement) return { ...updated, fields: current.fields };

  let replaced = false;
  const fields = current.fields.map((field) => {
    if (field.field_id !== fieldId) return field;
    replaced = true;
    return replacement;
  });
  if (!replaced) fields.push(replacement);
  return { ...updated, fields };
}

function rowFromComparison(
  comparison: FTWilliamsComparisonField,
  field: ExtractedField | undefined,
  index: number,
  rejectedField?: ClientRejectedField,
): ReviewDecisionRow {
  const label = comparison.label || field?.mapped_label || field?.source_field_name || "FT Williams field";
  const group = rejectedField ? "TECHNICAL" : groupForComparison(comparison, field);
  const proposed = comparison.proposed_value || comparison.staged_value || field?.proposed_value || "";
  const normalized = comparison.validation_normalized_value;
  const original = proposed.trim().replace(/\s+/g, " ");
  return {
    key: comparison.field_id || `${comparison.rule_key || comparison.ftw_tag || label}-${index}`,
    fieldId: comparison.field_id,
    label,
    formLabel: comparison.form_type === "FORM_5500" ? "Form 5500" : "Schedule A",
    section: field ? sectionForField(field) : sectionForLabel(label),
    sourceLabel: sourceLabelForComparison(comparison, field),
    currentFtw: comparison.current_value || "",
    extracted: comparison.extracted_value || field?.value || "",
    proposed,
    shortenedProposal: comparison.validation_expected_format?.startsWith("Text up to ")
      && normalized && normalized.length < original.length && original.startsWith(normalized)
      ? normalized : undefined,
    issue: rejectedField?.reason || issueForComparison(comparison, field, group),
    statusLabel: rejectedField ? "Rejected by FTW" : reviewedStatusLabel(group, field, comparison),
    group,
    priority: comparison.priority,
    confidence: comparison.confidence,
    extractedField: field,
    failedByFtw: Boolean(rejectedField),
    ftwFailureReason: rejectedField ? rejectedFieldDescription(rejectedField) : undefined,
    validationStatus: comparison.validation_status,
    validationBlocking: Boolean(comparison.validation_blocking),
    staged: Boolean(comparison.staged_value && !rejectedField),
    validationExpectedFormat: comparison.validation_expected_format || undefined,
    decision: comparison.decision,
  };
}

function rowFromExtractedField(field: ExtractedField): ReviewDecisionRow {
  const group = groupForExtractedField(field);
  return {
    key: field.id || `${fieldRuleKey(field) || field.source_field_name}-${field.status}`,
    fieldId: field.id,
    label: field.mapped_label || field.source_field_name,
    formLabel: formLabel(field),
    section: sectionForField(field),
    sourceLabel: sourceLabelForField(field),
    currentFtw: field.ftw_current_value || "",
    extracted: field.value || "",
    proposed: field.proposed_value || "",
    issue: field.status_reason || reasonForField(field),
    statusLabel: reviewedStatusLabel(group, field),
    group,
    priority: field.priority,
    confidence: field.confidence,
    extractedField: field,
  };
}

function groupForComparison(comparison: FTWilliamsComparisonField, field?: ExtractedField): ReviewRowGroup {
  if (comparison.update_exclusion_reason?.startsWith("Managed in the Schedule A broker rows")) return "SAME";
  if (comparison.staged_value) return "WILL_UPDATE";
  if (comparison.decision === "CONFLICT") return "NEEDS_DECISION";
  if (comparison.decision === "BLOCKED") return "TECHNICAL";
  if (comparison.decision === "WILL_UPDATE") return "WILL_UPDATE";
  if (comparison.decision === "SKIP_EMPTY") return "MISSING";
  if (comparison.decision === "KEEP_CURRENT" || comparison.decision === "NO_CHANGE") return "SAME";
  if (comparison.validation_blocking) return "TECHNICAL";
  if (field?.status === "EDITED") return comparison.changed && comparison.update_included ? "WILL_UPDATE" : "SAME";
  if (comparison.extraction_status === "MISSING" || field?.status === "MISSING") return "MISSING";
  if (comparison.extraction_status === "LOW_CONFIDENCE" || field?.status === "LOW_CONFIDENCE") {
    return comparison.changed && comparison.update_included ? "LOW_CONFIDENCE" : "SAME";
  }
  if (comparison.extraction_status === "UNMAPPED" || field?.status === "UNMAPPED") return "TECHNICAL";
  if (comparison.changed && comparison.update_included) return "WILL_UPDATE";
  if (comparison.changed) return "TECHNICAL";
  return "SAME";
}

function groupForExtractedField(field: ExtractedField): ReviewRowGroup {
  if (field.status === "MISSING") return "MISSING";
  if (field.status === "LOW_CONFIDENCE") return "LOW_CONFIDENCE";
  if (field.status === "UNMAPPED") return "TECHNICAL";
  return field.status === "EDITED" ? "WILL_UPDATE" : "SAME";
}

function issueForComparison(comparison: FTWilliamsComparisonField, field: ExtractedField | undefined, group: ReviewRowGroup) {
  if (comparison.validation_message) {
    const expected = comparison.validation_expected_format ? ` Expected: ${comparison.validation_expected_format}.` : "";
    return `${comparison.validation_message}.${expected}`.replace("..", ".");
  }
  if (field?.status === "EDITED" && group === "WILL_UPDATE") return "Reviewer confirmed this FT Williams update.";
  if (field?.status === "EDITED" && comparison.changed && !comparison.update_included) {
    if (comparison.update_exclusion_reason) return comparison.update_exclusion_reason;
    return "Reviewed successfully. This field is not supported for FT Williams updates.";
  }
  if (field?.status === "EDITED" && group === "SAME") return "Reviewer confirmed the current FT Williams value.";
  if (comparison.decision_reason) return [comparison.decision_reason, ...(comparison.processing_warnings || []).map((warning) => `Information: ${warning}`)].join(" ");
  if (field?.status_reason) return field.status_reason;
  if (group === "MISSING") return "Required source value was not found.";
  if (group === "LOW_CONFIDENCE") return `Confidence ${percent(comparison.confidence)} needs review.`;
  if (group === "WILL_UPDATE") return comparison.current_value ? "Proposed value differs from current FTW." : "FTW current value is blank.";
  if (group === "NEEDS_DECISION") return "Review this value when needed. Other selected changes can still be sent.";
  return "Current FTW and proposed value match.";
}

function statusLabelForGroup(group: ReviewRowGroup) {
  if (group === "TECHNICAL") return "Prerequisite";
  if (group === "WILL_UPDATE") return "Will update";
  if (group === "MISSING") return "Missing";
  if (group === "LOW_CONFIDENCE") return "Low confidence";
  if (group === "NEEDS_DECISION") return "Review";
  return "Same";
}

function reviewedStatusLabel(group: ReviewRowGroup, field?: ExtractedField, comparison?: FTWilliamsComparisonField) {
  if (comparison?.update_exclusion_reason?.startsWith("Managed in the Schedule A broker rows")) return "Managed in broker rows";
  if (comparison?.staged_value) return "Staged · review before sending";
  if (comparison?.decision === "CONFLICT") return "Conflict";
  if (comparison?.validation_status === "REVIEW_REQUIRED" && comparison.validation_blocking) return "Needs review";
  if (comparison?.decision === "BLOCKED") return "Blocked";
  if (comparison?.decision === "KEEP_CURRENT") return "Keep current";
  if (comparison?.decision === "SKIP_EMPTY") return "Skipped — both blank";
  if (comparison?.decision === "NO_CHANGE") return "No change";
  if (comparison?.validation_status === "INVALID") return "Invalid FT Williams format";
  if (comparison?.validation_status === "REQUIRED") return "Required";
  if (comparison?.validation_status === "REVIEW_REQUIRED") return "Review required";
  if (comparison?.validation_status === "UNSUPPORTED") return "Review only · not supported";
  if (field?.status !== "EDITED") return statusLabelForGroup(group);
  if (comparison?.changed && comparison.update_exclusion_reason) return "Review only · more FTW details required";
  if (comparison?.changed && !comparison.update_included) return "Review only · not supported";
  if (group === "WILL_UPDATE") {
    return `Will update FT Williams: ${displayFtwChangeValue(comparison?.current_value)} → ${displayFtwChangeValue(comparison?.proposed_value || field?.proposed_value)}`;
  }
  if (group === "SAME") return "No change · current FT Williams value kept";
  return "Resolved";
}

function displayFtwChangeValue(value?: string | null) {
  const text = String(value || "").trim();
  return text || "blank";
}

function isActionRequiredRow(row: ReviewDecisionRow) {
  if (row.failedByFtw || row.validationBlocking) return false;
  if (row.decision) return row.decision === "CONFLICT";
  if (row.extractedField?.status === "EDITED") return false;
  return row.group === "NEEDS_DECISION";
}

function isDecisionTabRow(row: ReviewDecisionRow) {
  return !row.staged && isActionRequiredRow(row);
}

function rejectedFieldForComparison(comparison: FTWilliamsComparisonField, review: FTWilliamsReview | null): ClientRejectedField | undefined {
  const rejectedFields = review?.client_error?.rejected_fields || [];
  if (!rejectedFields.length) return undefined;
  return rejectedFields.find((field) => {
    if (field.field_id && comparison.field_id && field.field_id === comparison.field_id) return true;
    if (field.tag && comparison.ftw_tag && field.tag === comparison.ftw_tag) return true;
    return false;
  });
}

function rejectedFieldDescription(field: ClientRejectedField) {
  const details = [field.reason];
  if (field.value) details.push(`Sent: ${field.value}`);
  if (field.suggested_value) details.push(`Suggested: ${field.suggested_value}`);
  return details.filter(Boolean).join(" ");
}

function sourceLabelForComparison(comparison: FTWilliamsComparisonField, field?: ExtractedField) {
  if (comparison.source_document_type === "PLAN_WORKSHEET" || field?.source_document_type === "PLAN_WORKSHEET") return "Worksheet";
  if (comparison.source_document_type === "SCHEDULE_A" || field?.source_document_type === "SCHEDULE_A") return "Schedule A PDF";
  return "ShareFile";
}

function sourceLabelForField(field: ExtractedField) {
  if (field.source_document_type === "PLAN_WORKSHEET") return "Worksheet";
  if (field.source_document_type === "SCHEDULE_A") return "Schedule A PDF";
  return "ShareFile";
}

function sectionForLabel(label: string) {
  return sectionForField({
    id: "label-only",
    filing_id: "",
    source_field_name: label,
    normalized_field_name: label,
    priority: "LOW",
    value: "",
    proposed_value: "",
    confidence: 0,
    status: "MATCHED",
  } as ExtractedField);
}

function fieldRuleKey(field: ExtractedField) {
  return (field as ExtractedField & { mapped_rule_key?: string | null }).mapped_rule_key || "";
}

function compareReviewRows(a: ReviewDecisionRow, b: ReviewDecisionRow) {
  const groupOrder: Record<ReviewRowGroup, number> = {
    TECHNICAL: 0,
    MISSING: 0,
    LOW_CONFIDENCE: 1,
    NEEDS_DECISION: 2,
    WILL_UPDATE: 3,
    SAME: 4,
  };
  const priorityOrder: Record<string, number> = { HIGH: 0, MEDIUM: 1, LOW: 2, IGNORE: 3 };
  return (
    groupOrder[a.group] - groupOrder[b.group] ||
    (priorityOrder[a.priority] ?? 9) - (priorityOrder[b.priority] ?? 9) ||
    a.label.localeCompare(b.label)
  );
}

function FieldTableRow({ field, selected, onSelect }: { field: ExtractedField; selected: boolean; onSelect: () => void }) {
  const section = sectionForField(field);
  const title = field.mapped_label || field.source_field_name;
  const subtitle = fieldSubtitle(field, title);
  return (
    <tr className={selected ? "selected" : ""} tabIndex={0} onClick={onSelect} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(); } }}>
      <td>
        <strong>{title}</strong>
        {subtitle ? <small>{subtitle}</small> : null}
      </td>
      <td>
        <span className="form-type-cell">{formLabel(field)}</span>
        <small>{section}</small>
      </td>
      <td>{field.value || <span className="muted-value">Not found</span>}</td>
      <td>{field.proposed_value || <span className="muted-value">-</span>}</td>
      <td><span className={`field-status status-${field.status.toLowerCase()}`}>{field.status.replaceAll("_", " ")}</span></td>
      <td>
        <div className="table-confidence">
          <strong>{percent(field.confidence)}</strong>
          <div className="confidence-track"><i className={`confidence-${confidenceTone(field.confidence)}`} style={{ width: percent(field.confidence) }} /></div>
        </div>
      </td>
      <td><span className={`badge priority-${field.priority.toLowerCase()}`}>{field.priority}</span></td>
      <td>
        <button className="icon-button table-eye-button" type="button" aria-label="Inspect field" onClick={(event) => { event.stopPropagation(); onSelect(); }}>
          <Eye size={17} />
        </button>
      </td>
    </tr>
  );
}

function FieldReviewModal({
  expectedFormat,
  field,
  onClose,
  onSave,
  saving,
  validationError,
}: {
  expectedFormat?: string;
  field: ExtractedField;
  onClose: () => void;
  onSave: (fieldId: string, proposedValue: string, options?: FieldSaveOptions) => Promise<boolean>;
  saving: boolean;
  validationError?: string;
}) {
  const [draft, setDraft] = useState(field?.proposed_value ?? "");
  const [inlineError, setInlineError] = useState(validationError || "");
  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, dialogRef, onClose);

  useEffect(() => {
    setDraft(field?.proposed_value ?? "");
    setInlineError(validationError || "");
  }, [field?.id, field?.proposed_value, validationError]);

  async function save(value: string, options: FieldSaveOptions = {}) {
    const saved = await onSave(field.id, value, options);
    if (saved) onClose();
  }

  return (
    <div className="field-modal-layer" role="presentation">
      <button className="field-modal-scrim" type="button" onClick={onClose} aria-label="Close field review" />
      <section ref={dialogRef} tabIndex={-1} className="field-review-modal card" role="dialog" aria-modal="true" aria-label="Field review details">
        <div className="field-review-modal-head">
          <div>
            <span className="eyebrow">Field Review</span>
            <h2>{field.mapped_label || field.source_field_name}</h2>
            <div className="field-review-pills">
              <span className={`badge priority-${field.priority.toLowerCase()}`}>{priorityLabel(field.priority)}</span>
              <span className={`field-status status-${field.status.toLowerCase()}`}>{field.status.replaceAll("_", " ")}</span>
              <span>{formLabel(field)}</span>
              <span>{sectionForField(field)}</span>
            </div>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close field review modal"><X size={18} /></button>
        </div>

        <div className="field-review-modal-grid field-review-modal-grid-simple">
          <div className="inspector-block field-review-values-block">
            <div className="field-review-section-heading">
              <div>
                <h3>Value comparison</h3>
                <p>Confirm the extracted value before it is prepared for FT Williams.</p>
              </div>
            </div>
            <div className="modal-values-grid">
              <label className="field-review-value-card field-review-value-source">
                <span className="field-review-value-label"><FileText size={15} /> Extracted from ShareFile</span>
                <input className="input" value={field.value || "Not found"} disabled />
                <small>Original value returned by extraction.</small>
              </label>
              <label className="field-review-value-card field-review-value-proposed">
                <span className="field-review-value-label"><Sparkles size={15} /> Proposed to FT Williams</span>
                <input
                  ref={inputRef}
                  aria-invalid={Boolean(inlineError)}
                  className={`input ${inlineError ? "input-invalid" : ""}`}
                  value={draft}
                  onChange={(event) => {
                    setDraft(event.target.value);
                    setInlineError("");
                  }}
                  disabled={saving}
                  placeholder={expectedFormat || "Enter the FT Williams value"}
                />
                {inlineError ? <small className="field-validation-error"><AlertTriangle size={14} /> {inlineError}</small> : null}
                <small className="field-edit-hint">
                  {expectedFormat ? `FT Williams format: ${expectedFormat}. ` : ""}
                  Edit if needed, then confirm. Empty values must be marked missing.
                </small>
              </label>
            </div>
          </div>

          <div className="field-review-insights">
            <div className="field-review-insight-card field-review-confidence-card">
              <div className="inspector-confidence-head">
                <span>Extraction confidence</span>
                <strong>{percent(field.confidence)}</strong>
              </div>
              <div className="confidence-track inspector-confidence">
                <i className={`confidence-${confidenceTone(field.confidence)}`} style={{ width: percent(field.confidence) }} />
              </div>
              <small>Confidence reported for this extracted value.</small>
            </div>

            <div className="field-review-insight-card field-review-rule-card">
              <div className="field-review-insight-head">
                <span>Rule match</span>
                <span className={`field-status status-${field.status.toLowerCase()}`}>{field.status === "MATCHED" ? "Exact Match" : field.status.replaceAll("_", " ")}</span>
              </div>
              <p>{field.status_reason || reasonForField(field)}</p>
            </div>
          </div>
        </div>

        <div className="field-review-modal-actions">
          <div className="field-review-action-group field-review-secondary-actions">
            <button className="button secondary" disabled={saving} onClick={() => { inputRef.current?.focus(); inputRef.current?.select(); }}>
              <Edit3 size={16} /> Edit Value
            </button>
            <button className="button danger" disabled={saving} onClick={() => save("", { markMissing: true })}>
              <Ban size={16} /> Mark Missing
            </button>
          </div>
          <div className="field-review-action-group field-review-primary-actions">
            <button className="button secondary" disabled={saving} onClick={onClose}>Cancel</button>
            <button className="button" disabled={saving || !draft.trim()} onClick={() => save(draft)}>
              {saving ? <InlineLoader label="Saving value" /> : <><CheckCircle2 size={16} /> {draft === (field.proposed_value ?? "") ? "Confirm Proposed" : "Save Value"}</>}
            </button>
          </div>
        </div>
      </section>
    </div>
  );
}

function contractTypeLabel(type: ScheduleAContractType | string | null | undefined) {
  if (type === "EXPERIENCE_RATED") return "Experience rated";
  if (type === "NONEXPERIENCE_RATED") return "Nonexperience rated";
  if (type === "NEEDS_REVIEW") return "Needs type review";
  return "Type unknown";
}

function filterOptionLabel(option: string) {
  if (option === "SCHEDULE_A") return "ShareFile Schedule A";
  if (option === "FORM_5500") return "ShareFile Plan Worksheet";
  if (["EXPERIENCE_RATED", "NONEXPERIENCE_RATED", "NEEDS_REVIEW", "UNKNOWN"].includes(option)) {
    return contractTypeLabel(option);
  }
  return option.replaceAll("_", " ");
}

function fieldAllowedForContractType(field: ExtractedField, contractType: ScheduleAContractType) {
  if (field.form_type !== "SCHEDULE_A") return true;
  const ruleKey = fieldRuleKey(field);
  const derivedZero = isAutomaticallyDerivedZero(field);
  if (contractType === "EXPERIENCE_RATED" && NONEXPERIENCE_SCHEDULE_A_RULES.has(ruleKey)) return derivedZero;
  if (contractType === "NONEXPERIENCE_RATED" && NONEXPERIENCE_DERIVED_ZERO_RULES.has(ruleKey)) return derivedZero;
  return ruleAllowedForContractType(ruleKey, contractType);
}

function comparisonAllowedForContractType(
  comparison: FTWilliamsComparisonField,
  field: ExtractedField | undefined,
  contractType: ScheduleAContractType,
) {
  if (comparison.form_type !== "SCHEDULE_A") return true;
  if (field) return fieldAllowedForContractType(field, contractType);
  return ruleAllowedForContractType(comparison.rule_key || (field ? fieldRuleKey(field) : ""), contractType);
}

function isAutomaticallyDerivedZero(field: ExtractedField) {
  const numericValue = Number(String(field.proposed_value || "").replace(/[$,]/g, ""));
  return numericValue === 0 && field.status_reason?.startsWith("Automatically derived") === true;
}

function ruleAllowedForContractType(ruleKey: string, contractType: ScheduleAContractType) {
  if (contractType === "EXPERIENCE_RATED") return !NONEXPERIENCE_SCHEDULE_A_RULES.has(ruleKey);
  if (contractType === "NONEXPERIENCE_RATED") return !EXPERIENCE_SCHEDULE_A_RULES.has(ruleKey);
  return !EXPERIENCE_SCHEDULE_A_RULES.has(ruleKey) && !NONEXPERIENCE_SCHEDULE_A_RULES.has(ruleKey);
}

function SelectFilter({ label, value, options, onChange }: { label: string; value: FilterValue; options: string[]; onChange: (value: FilterValue) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  const selectOptions = [
    { value: "ALL", label: "All" },
    ...options.map((option) => ({ value: option, label: filterOptionLabel(option) })),
  ];
  const selected = selectOptions.find((option) => option.value === value) || selectOptions[0];

  useEffect(() => {
    function onPointerDown(event: PointerEvent) {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, []);

  return (
    <div className="filter-dropdown review-filter-dropdown" ref={ref}>
      <button
        className="filter-dropdown-trigger"
        type="button"
        onClick={() => setOpen((current) => !current)}
        aria-expanded={open}
      >
        <span className="filter-dropdown-label">{label}</span>
        <strong>{selected.label}</strong>
        <ChevronDown size={16} />
      </button>
      {open ? (
        <div className="filter-dropdown-menu">
          {selectOptions.map((option) => (
            <button
              className={option.value === value ? "selected" : ""}
              key={option.value}
              type="button"
              onClick={() => {
                onChange(option.value);
                setOpen(false);
              }}
            >
              <span>{option.label}</span>
              {option.value === value ? <Check size={16} /> : null}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ProcessingPanel({ filing }: { filing: FilingDetail }) {
  const latestJob = (filing.jobs || [])[0];
  const status = filing.status || "UPLOADED";
  const displayStatus = status.replaceAll("_", " ");
  const activeStage = status === "QUEUED" || status === "UPLOADED"
    ? 0
    : status === "EXTRACTING"
      ? 1
      : status === "EXTRACTED"
        ? 2
        : 3;
  const headline = activeStage === 0
    ? "Your filing is in the processing queue"
    : activeStage === 1
      ? "We’re reading your filing"
      : activeStage === 2
        ? "We’re organizing the extracted data"
        : "We’re preparing your review";
  const stages = [
    { label: "File received", detail: "Your filing package is secure and ready.", icon: <FileText size={20} /> },
    { label: "Reading documents", detail: "Key filing details are being extracted.", icon: <Sparkles size={20} /> },
    { label: "Matching filing fields", detail: "Values are being mapped to review rules.", icon: <ListChecks size={20} /> },
    { label: "Preparing review", detail: "Your FT Williams comparison is being assembled.", icon: <ShieldCheck size={20} /> },
  ];

  return (
    <section className="extraction-progress-shell card" role="status" aria-live="polite" aria-label={`Filing extraction in progress: ${latestJob?.status || displayStatus}`}>
      <div className="extraction-progress-glow" aria-hidden="true" />
      <header className="extraction-progress-intro">
        <div className="extraction-progress-mark" aria-hidden="true">
          <Sparkles size={30} />
        </div>
        <div className="extraction-progress-kicker"><span /> Automated review in progress</div>
        <h1>{headline}</h1>
        <p>ERISAPros is securely analyzing the documents and matching the results to FT Williams. This usually takes a few minutes.</p>
        <div className="extraction-progress-live"><span /> Processing now</div>
      </header>

      <div className="extraction-progress-stages" aria-label="Extraction stages">
        {stages.map((stage, index) => {
          const state = index < activeStage ? "complete" : index === activeStage ? "current" : "pending";
          return (
            <div className={`extraction-progress-stage ${state}`} key={stage.label}>
              <div className="extraction-progress-stage-icon" aria-hidden="true">
                {state === "complete"
                  ? <CheckCircle2 size={22} />
                  : state === "current"
                    ? <RefreshCw className="extraction-progress-spinner" size={22} />
                    : stage.icon}
              </div>
              <div>
                <span>Step {index + 1}</span>
                <strong>{stage.label}</strong>
                <small>{stage.detail}</small>
              </div>
            </div>
          );
        })}
      </div>

      <footer className="extraction-progress-footer">
        <div className="extraction-progress-file">
          <FileText size={18} />
          <span><small>Processing filing</small><strong>{formatFilingDisplayName(filing.file_name)}</strong></span>
        </div>
        <div className="extraction-progress-reassurance">
          <ShieldCheck size={18} />
          <span><strong>You can safely leave this page.</strong><small>Processing continues in the background and this review updates automatically.</small></span>
        </div>
      </footer>
    </section>
  );
}

function ExtractionFailurePanel({ busy, onRetry }: { busy: boolean; onRetry: () => void }) {
  return (
    <section className="extraction-failure-shell card" role="alert">
      <div className="extraction-failure-mark" aria-hidden="true"><XCircle size={30} /></div>
      <span className="extraction-failure-kicker">Extraction needs attention</span>
      <h1>We couldn’t finish preparing this filing</h1>
      <p>A temporary issue interrupted document processing. Your original filing is safe, and you can restart extraction without uploading it again.</p>
      <button className="button extraction-retry-button" type="button" disabled={busy} onClick={onRetry}>
        {busy ? <InlineLoader label="Restarting extraction" /> : <><RefreshCw size={17} /> Try extraction again</>}
      </button>
      <small>If the issue continues, contact support and include the filing name.</small>
    </section>
  );
}

function FilingReviewSkeleton() {
  return (
    <div className="review-page approval-workspace-page filing-review-skeleton" role="status" aria-live="polite" aria-label="Loading filing review">
      <main className="approval-workspace">
        <section className="skeleton-workflow card">
          {Array.from({ length: 5 }, (_, index) => <div key={index}><Skeleton className="skeleton-icon" /><span><Skeleton className="skeleton-line skeleton-line-medium" /><Skeleton className="skeleton-line skeleton-line-short" /></span></div>)}
        </section>
        <section className="skeleton-review-banner"><Skeleton className="skeleton-icon-small" /><div><Skeleton className="skeleton-line skeleton-line-wide" /><Skeleton className="skeleton-line skeleton-line-medium" /></div></section>
        <section className="approval-summary-strip skeleton-summary-strip">
          {Array.from({ length: 5 }, (_, index) => <div className="approval-summary-card" key={index}><Skeleton className="skeleton-line skeleton-line-short" /><Skeleton className="skeleton-line skeleton-line-wide" /><Skeleton className="skeleton-line skeleton-line-medium" /></div>)}
        </section>
        <section className="approval-decision-table-shell skeleton-review-table card">
          <div className="skeleton-review-toolbar"><div><Skeleton className="skeleton-line skeleton-line-wide" /><Skeleton className="skeleton-line skeleton-line-medium" /></div><div><Skeleton className="skeleton-button skeleton-button-wide" /><Skeleton className="skeleton-button skeleton-button-wide" /><Skeleton className="skeleton-button" /></div></div>
          <div className="skeleton-review-tabs">{Array.from({ length: 6 }, (_, index) => <Skeleton className="skeleton-pill" key={index} />)}</div>
          <div className="skeleton-review-rows">{Array.from({ length: 6 }, (_, index) => <div key={index}>{Array.from({ length: 6 }, (_, column) => <Skeleton className={`skeleton-line ${column === 0 ? "skeleton-line-wide" : "skeleton-line-medium"}`} key={column} />)}</div>)}</div>
        </section>
      </main>
    </div>
  );
}

function FTWilliamsLoadingPanel({ autoQuery, sendBusy }: { autoQuery: boolean; sendBusy: boolean }) {
  return (
    <section className="processing-panel ftw-loading-panel card" role="status" aria-live="polite">
      <RefreshCw size={20} />
      <div>
        <h2>{sendBusy ? "Sending Approved Data to FT Williams" : "Fetching Current FT Williams Data"}</h2>
        <p>
          {sendBusy
            ? "Buttons are locked while the selected update XML is sent and the response is saved."
            : autoQuery
              ? "Extraction is complete. ERISAPros is automatically loading current Form 5500 and Schedule A values for comparison."
              : "Buttons are locked while the current Form 5500 and Schedule A values are loaded for comparison."}
        </p>
      </div>
    </section>
  );
}

function sectionForField(field: ExtractedField) {
  if (fieldRuleKey(field).startsWith("schedule_a_part_iii_")) return "Financial / Premium Info";
  const label = `${field.mapped_label || ""} ${field.ftw_field || ""} ${field.source_field_name}`.toLowerCase();
  if (label.includes("premium") || label.includes("claim") || label.includes("reserve") || label.includes("retention") || label.includes("taxes") || label.includes("dividend")) return "Financial / Premium Info";
  if (label.includes("insurance company") || label.includes("naic") || label.includes("carrier")) return "Insurance Carrier Info";
  if (label.includes("contract") || label.includes("policy")) return "Policy / Contract Info";
  if (label.includes("agent") || label.includes("broker") || label.includes("commission") || label.includes("fees") || label.includes("organization code")) return "Broker / Commission Info";
  if (label.includes("sponsor") || label.includes("plan name") || label.includes("plan number") || label.includes("administrator") || label.includes("ein")) return "Plan Sponsor Info";
  if (label.includes("participant") || label.includes("welfare") || label.includes("benefit arrangement") || label.includes("funding arrangement") || label.includes("characteristic")) return "Form 5500 Participant Info";
  return "Other FT Williams Fields";
}

function formLabel(field: ExtractedField) {
  if (field.form_type === "FORM_5500") return "Form 5500";
  if (field.form_type === "SCHEDULE_A") return "Schedule A";
  if (field.source_document_type === "PLAN_WORKSHEET") return "Form 5500";
  return "Schedule A";
}

function hasValue(field: ExtractedField) {
  return Boolean((field.proposed_value || field.value || "").trim());
}

function fieldSubtitle(field: ExtractedField, title: string) {
  const subtitle = field.ftw_field || field.source_field_name;
  return normalizeDisplayText(subtitle) === normalizeDisplayText(title) ? "" : subtitle;
}

function normalizeDisplayText(value: string) {
  return value.replace(/\s+/g, " ").trim().toLowerCase();
}

function compareFields(a: ExtractedField, b: ExtractedField) {
  const statusOrder: Record<string, number> = { MISSING: 0, LOW_CONFIDENCE: 1, UNMAPPED: 2, EDITED: 3, MATCHED: 4 };
  const priorityOrder: Record<string, number> = { HIGH: 0, MEDIUM: 1, LOW: 2, IGNORE: 3 };
  return (
    (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9) ||
    (priorityOrder[a.priority] ?? 9) - (priorityOrder[b.priority] ?? 9) ||
    (a.mapped_label || a.source_field_name).localeCompare(b.mapped_label || b.source_field_name)
  );
}

function confidenceTone(value: number) {
  if (value >= 0.9) return "high";
  if (value >= 0.8) return "medium";
  if (value > 0) return "low";
  return "missing";
}

function priorityLabel(priority: ExtractedField["priority"]) {
  if (priority === "HIGH") return "High Priority";
  if (priority === "MEDIUM") return "Medium Priority";
  if (priority === "LOW") return "Low Priority";
  return "Ignore";
}

function reasonForField(field: ExtractedField) {
  if (field.status === "MISSING") return `${field.priority} priority field was not found in the extraction output.`;
  if (field.status === "LOW_CONFIDENCE") return "Extractor returned this value below the confidence threshold.";
  if (field.status === "UNMAPPED") return "Extracted field did not match a FT Williams alias.";
  return "Matched to FT Williams field rule.";
}

function paginationItems(currentPage: number, totalPages: number) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index + 1);
  const pages = new Set([1, totalPages, currentPage, currentPage - 1, currentPage + 1]);
  return [...pages]
    .filter((page) => page >= 1 && page <= totalPages)
    .sort((a, b) => a - b)
    .reduce<(number | "...")[]>((items, page) => {
      const previous = items[items.length - 1];
      if (typeof previous === "number" && page - previous > 1) items.push("...");
      items.push(page);
      return items;
    }, []);
}

function isProcessingStatus(status: FilingDetail["status"]) {
  return ["QUEUED", "UPLOADED", "EXTRACTING", "EXTRACTED", "MAPPED", "QUERYING_FTW_CURRENT"].includes(status);
}
