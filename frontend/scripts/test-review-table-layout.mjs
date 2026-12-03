import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../src/pages/FilingReviewPage.tsx", import.meta.url), "utf8") + await readFile(new URL("../src/ui/BrokerRosterPanel.tsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");
const api = await readFile(new URL("../src/api.ts", import.meta.url), "utf8");

assert.match(
  styles,
  /@media \(max-height:\s*1200px\) and \(min-width:\s*821px\)[\s\S]*?\.approval-workspace-page \.approval-table-wrap\s*\{[^}]*max-height:\s*none;[^}]*overflow:\s*visible;/,
  "Short desktop viewports must keep the field rows visible above the broker editor.",
);
assert.match(
  api,
  /case 400:[\s\S]*?message:\s*receivedDetail\s*\|\|/,
  "Broker-save validation errors must show the server's useful field detail.",
);

assert.match(
  source,
  /automationNeedsNoOperatorAction\(filing, actionRequiredCount\)[\s\S]*?No action required/,
  "Approve and send controls should disappear while automation owns a safe filing.",
);
assert.match(
  source,
  /function AutomationWorkflowNotice[\s\S]*?Action Needed[\s\S]*?Automation stopped safely/,
  "The review page should explain automated progress and exceptions in plain language.",
);
assert.match(
  source,
  /function WorkflowStepper[\s\S]*?Intake[\s\S]*?Extraction[\s\S]*?FTW loaded[\s\S]*?Review[\s\S]*?FTW update/,
  "The filing should show one concise end-to-end progress tracker.",
);
assert.doesNotMatch(
  source,
  /<ol className="automation-progress"/,
  "The compact automation notice must not repeat the workflow already shown by WorkflowStepper.",
);
assert.match(
  source,
  /automation-workflow-controls[\s\S]*?automation-decision-summary[\s\S]*?local-agent-status/,
  "The compact notice should keep review actions and agent status together in one control row.",
);
assert.match(
  source,
  /automation-decision-summary[\s\S]*?Review decisions[\s\S]*?View decisions needing attention/,
  "Action Needed should use a compact decision summary with a direct review action.",
);
assert.doesNotMatch(
  source,
  /filing\.automation_reasons\?\.map/,
  "The workflow banner must not dump every raw validation message into the page.",
);
assert.match(
  styles,
  /\.automation-reason-list[\s\S]*?max-height:[^;]+;/,
  "Expanded decision details must remain visually bounded.",
);
assert.match(
  source,
  /showAdvancedReview[\s\S]*?Open Advanced Review/,
  "Safe automated filings should keep the detailed manual workspace behind Advanced Review.",
);
assert.match(
  source,
  /automationRequiresOperatorAction\(filing, actionRequiredCount\)[\s\S]*?<AutomationExceptionActions[\s\S]*?Resolve & Continue/,
  "Action Needed should replace the legacy multi-button toolbar with one contextual action.",
);
assert.match(
  source,
  /function automationRequiresOperatorAction[\s\S]*?automation_next_action !== "RESOLVE_ISSUES" \|\| currentDecisionCount > 0/,
  "A stale field-review automation status must not hide approval or FT Williams send actions after all current decisions are resolved.",
);
assert.match(
  source,
  /status === "SAFE_TO_SEND" && filing\.automation_next_action === "AUTO_SEND"/,
  "Only true auto-send ownership may replace the manual approval and send controls.",
);
assert.match(
  source,
  /waitingForManualSend[\s\S]*?Ready to update FT Williams[\s\S]*?send them to FT Williams/,
  "Manual-send mode should clearly present the approved filing's FT Williams update step.",
);
assert.match(
  source,
  /START_LOCAL_AGENT[\s\S]*?Check local agent[\s\S]*?Manual Bring Forward/,
  "An offline client-local agent must keep the manual Bring Forward fallback visible.",
);
assert.match(
  source,
  /nextAction === "CONFIRM_BRING_FORWARD"[\s\S]*?Confirm Bring Forward/,
  "Automated Bring Forward must stop for explicit user confirmation.",
);
assert.match(
  source,
  /function BringForwardConfirmationModal[\s\S]*?Confirm this plan and year/,
  "Bring Forward confirmation must show the exact target before automation starts.",
);
assert.match(
  api,
  /export async function confirmFTWilliamsBringForward[\s\S]*?\/ftw\/confirm-bring-forward/,
  "The client must record target-bound Bring Forward confirmation through the API.",
);
assert.match(
  source,
  /Local FT Williams agent:[\s\S]*?localAgentStatusLabel/,
  "The automated workflow should show a concise local-agent connection state.",
);
assert.match(
  source,
  /function localAgentStatusLabel[\s\S]*?Connected[\s\S]*?Login required[\s\S]*?Paused[\s\S]*?Pausing[\s\S]*?Resuming[\s\S]*?Waiting for account[\s\S]*?Offline/,
  "The review workspace must not label a paused, resuming, waiting, or login-required computer as offline.",
);
assert.match(
  source,
  /const LOCAL_AGENT_POLL_MS = 5000[\s\S]*?setInterval\(loadLocalAgentStatus, LOCAL_AGENT_POLL_MS\)/,
  "The review workspace must refresh agent connectivity promptly.",
);
assert.match(
  api,
  /export async function getFTWLocalAgentStatus[\s\S]*?\/ftwilliams\/local-agent\/status/,
  "The review workspace must query the local-agent heartbeat status.",
);

assert.match(
  api,
  /export async function resolveFTWilliamsPlanYearConflict[\s\S]*?\/ftw\/plan-year-resolution/,
  "The client must expose the explicit FT Williams plan-year resolution endpoint.",
);
assert.match(
  source,
  /function PlanYearConflictPanel[\s\S]*?Use worksheet dates[\s\S]*?Keep FT Williams dates/,
  "A plan-year conflict must show both coordinated reviewer choices.",
);
assert.match(
  source,
  /const planYearConflictRequired = Boolean\([\s\S]*?plan_year_conflict[\s\S]*?!ftwReview\?\.plan_year_resolution/,
  "An unresolved plan-year conflict must be tracked as an approval blocker.",
);
assert.match(
  source,
  /const hasPendingFtwUpdate = Boolean\([\s\S]*?update_xml_5500[\s\S]*?update_xml_schedule_a/,
  "Send readiness must require a real outgoing FT Williams payload.",
);
const sendReadinessSource = source.match(/const ftwReadyToSend = Boolean\(([\s\S]*?)\n  \);/)?.[1] || "";
assert.doesNotMatch(
  sendReadinessSource,
  /current_query_success|current_query_complete|form5500SafetyReady|scheduleASafetyReady|scheduleABrokersReady|actionRequiredCount/,
  "Resolved review warnings and stale current-query flags must not keep a valid approved payload disabled.",
);

assert.match(
  source,
  /if \(option === "SCHEDULE_A"\) return "ShareFile Schedule A";/,
  "Schedule A form filter must use the ShareFile Schedule A label.",
);
assert.match(
  source,
  /if \(option === "FORM_5500"\) return "ShareFile Plan Worksheet";/,
  "Form 5500 form filter must use the ShareFile Plan Worksheet label.",
);

const expectedHeaderOrder = /<th>Field<\/th>\s*<th>Extracted<\/th>\s*<th>Current FTW<\/th>\s*<th>Proposed To Send<\/th>\s*<th>Status<\/th>/g;
assert.equal(
  [...source.matchAll(expectedHeaderOrder)].length,
  2,
  "Every review table must use the compact five-column comparison layout.",
);
assert.doesNotMatch(source, /<th>Decision<\/th>/, "Decision controls must be inline below Proposed To Send.");

const brokerRowsPosition = source.indexOf("<ScheduleABrokerRowsPanel");
const comparisonTablePosition = source.indexOf('<table className="approval-decision-table">');
const comparisonFooterPosition = source.indexOf('<div className="approval-preview-footer">');
assert.ok(brokerRowsPosition > comparisonTablePosition, "Schedule A broker rows must appear below the field comparison table.");
assert.ok(brokerRowsPosition > comparisonFooterPosition, "Schedule A broker rows must appear at the bottom of the comparison workspace.");

assert.match(
  source,
  /<td[^>]*>\{row\.extracted \|\|[\s\S]*?<\/td>\s*<td[^>]*>\{row\.currentFtw \|\|/,
  "Review rows must render extracted values before current FTW values.",
);

console.log("Review table labels and column order passed.");

assert.match(
  source,
  /label="Decisions Needed"/,
  "The primary review view must clearly group genuine decision conflicts.",
);
assert.match(
  source,
  /label="Will Update FTW"/,
  "The outgoing FT Williams changes must have a dedicated view.",
);
assert.doesNotMatch(
  source,
  /label="Ready \/ Same"/,
  "Same values must not occupy a primary review tab.",
);
assert.match(
  source,
  /function ReviewPrimaryActions/,
  "Primary workflow actions must be rendered contextually.",
);
assert.match(
  source,
  /<button className="button secondary" type="button" disabled=\{queryBusy\} onClick=\{onQuery\}>[\s\S]*?Query FTW Current/,
  "Query FTW Current must remain directly available after current FTW data has loaded.",
);
assert.match(
  source,
  /bringForwardRequired=\{bringForwardRequired\}[\s\S]*?onOpenBringForward=\{openFtwBringForward\}/,
  "The main filing actions must receive the Bring Forward state and action.",
);
assert.match(
  source,
  /bringForwardRequired \? \([\s\S]*?Open FTW Bring Forward/,
  "Bring Forward must be directly visible in the main filing actions when the current-year record is missing.",
);
assert.doesNotMatch(
  source,
  /disabled=\{busy \|\| !ftwCurrentLoaded\}/,
  "Approval must not be disabled by FTW query state; query safety belongs to the send action.",
);
assert.doesNotMatch(
  source,
  /title=\{!ftwCurrentLoaded \? "Query FTW Current before approving\." : undefined\}/,
  "Approval must not tell reviewers to query FTW when field review is already complete.",
);
assert.match(
  source,
  /function FilingGuidancePanel/,
  "The page must show one compact source-aware guidance message.",
);
assert.match(
  source,
  /function ScheduleASelectionStep/,
  "Multiple Schedule A candidates must be resolved in a visible workflow step.",
);
assert.match(
  source,
  /ftwScheduleMatch \? "Best match selected" : ftwScheduleNeedsDecision \? "Needs your decision"/,
  "The FTW Loaded step must distinguish a safe automatic match from a required reviewer decision.",
);
assert.match(
  source,
  /const ftwScheduleIsNew = Boolean\(filing\.ftw_review\?\.schedule_a_match\?\.create_new\);[\s\S]*?ftwScheduleIsNew \? "New Schedule A prepared" : ftwScheduleMatch \? "Best match selected"/,
  "The compact workflow step must identify a prepared new Schedule A.",
);
assert.match(
  source,
  /<small>FTW match<\/small><strong>\{scheduleAMatchLabel\}<\/strong>/,
  "The filing summary must report a Schedule A match only when a specific Schedule A selection exists.",
);
assert.match(
  source,
  /const scheduleAMatchLabel = scheduleAIsNew \? "New prepared" : ftwReview\?\.schedule_a_match \? "Matched" : "Pending";/,
  "The filing summary must identify a prepared new Schedule A instead of calling it an existing match.",
);
assert.doesNotMatch(
  source,
  /<small>FTW match<\/small>[\s\S]{0,160}customer_id/,
  "A customer or plan lookup must not be presented as a selected Schedule A match.",
);
assert.match(
  source,
  /\(filing\.ftw_review\?\.schedule_a_candidates \|\| \[\]\)\.length \|\| filing\.ftw_review\?\.bring_forward_required/,
  "A missing current Schedule A that requires Bring Forward must keep FTW Loaded in the decision state.",
);
assert.match(
  source,
  /label=\{scheduleAIsNew \? "New Schedule A prepared" : scheduleMatchSelected \? "Best match selected" : scheduleDecisionRequired \? "Needs your decision"/,
  "The FTW Loaded dialog must repeat the Schedule A match decision clearly.",
);
assert.match(
  source,
  /const scheduleDecisionRequired = Boolean\(\s*\(review\?\.current_query_success \|\| ftwCurrentLoaded\)/,
  "An intentionally incomplete snapshot with unmatched candidates must still open as Needs your decision, not Processing.",
);
assert.match(
  source,
  /Selected Schedule A[\s\S]*?Match score \{selectedScheduleScore\}/,
  "The FTW Loaded dialog must show the selected Schedule A and its match score.",
);
assert.match(
  source,
  /Create new Schedule A[\s\S]*?Existing Schedule A records stay unchanged/,
  "The primary FTW Loaded workflow must offer a safe new Schedule A path.",
);
assert.match(
  source,
  /const canChooseScheduleA = Boolean\([\s\S]*?review\?\.current_query_success[\s\S]*?!review\?\.bring_forward_required/,
  "The create-new path must remain available when FT Williams has no existing Schedule A candidates.",
);
assert.match(
  source,
  /Use as new Schedule A/,
  "Creating a Schedule A must require an explicit confirmation after identity review.",
);
assert.match(
  source,
  /create_new:\s*true/,
  "The new Schedule A choice must be sent through the existing reviewed match API.",
);
assert.match(
  source,
  /const recommended = Boolean\(recommendedSequence && sequence === recommendedSequence\);/,
  "Only the backend-selected safe Schedule A may be labelled as recommended.",
);
assert.match(
  source,
  /function FTWVerificationSummary/,
  "FT Williams send results must show verified and remaining field counts.",
);
assert.match(
  source,
  /if \(row\.extractedField\?\.status === "EDITED"\) return false;/,
  "A reviewer-confirmed field must immediately leave the Decisions Needed count.",
);
assert.match(
  source,
  /comparison\.decision === "WILL_UPDATE"[\s\S]*?return "WILL_UPDATE"/,
  "A backend-safe update must be grouped for automatic FT Williams update regardless of OCR confidence.",
);
assert.match(
  source,
  /const brokerActionRequiredIndexes = new Set\([\s\S]*?scheduleABrokerMatches\.filter\(\(match\) => !match\.resolved\)/,
  "Unresolved broker matches must be included in the Decisions Needed count.",
);
assert.match(
  source,
  /No field decisions are required\. Complete the workflow action above to continue\./,
  "A workflow-only blocker must not present an empty field table as an unexplained error.",
);
assert.match(
  source,
  /activeTab === "ALL" \|\| \(activeTab === "NEEDS_DECISION" && brokerActionRequiredCount > 0\)/,
  "Broker rows must appear by default only when they require a human decision.",
);
assert.match(
  source,
  /if \(field\?\.status === "EDITED"\) return comparison\.changed && comparison\.update_included \? "WILL_UPDATE" : "SAME";/,
  "A reviewer-confirmed field must enter Will Update only when the FTW update contract includes it.",
);
assert.match(
  source,
  /mergeFieldDecisionReview\(current\.ftw_review, result\.ftw_review, fieldId\)/,
  "Saving one field must merge only that field's FT Williams comparison instead of replacing unrelated rows.",
);
assert.match(source, /Review only · not supported/, "Unsupported FTW fields must be labelled as review-only rather than resolved.");
assert.match(source, /Managed in broker rows/, "Structured multi-broker fields must not be labelled as unsupported.");
assert.match(
  source,
  /hideStructuredBrokerFields && isStructuredBrokerSummaryRule\(comparison\.rule_key\)/,
  "Structured broker rows must hide duplicate flat broker comparison fields.",
);
assert.match(
  source,
  /hideStructuredBrokerFields && isStructuredBrokerSummaryRule\(fieldRuleKey\(field\)\)/,
  "Structured broker rows must also hide duplicate extracted-only broker fields.",
);
assert.match(
  source,
  /buildReviewDecisionRows\(fields, filing\?\.ftw_review \|\| null, scheduleAContractType, false, Boolean\(scheduleABrokerRows\.length\)\)/,
  "The comparison workspace must enable broker-summary hiding whenever the structured broker table is present.",
);
assert.match(source, /Add as new/, "Unmatched extracted brokers must offer an explicit new-row decision.");
assert.match(source, /setFTWilliamsScheduleABrokerMatches/, "Broker match decisions must be saved through the FT Williams review API.");
assert.match(source, /Verified brokers continue automatically/, "Verified brokers do not require another approval.");
assert.match(source, /heading\.current\?\.scrollIntoView/, "Opening a broker review brings its controls into view.");
assert.match(
  styles,
  /\.broker-edit-toolbar\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0;/,
  "Broker Save and Cancel actions must remain visible inside the scrolling table.",
);
assert.match(source, /Exclude from replacement/, "Reviewers must be able to exclude a duplicate broker row.");
assert.match(api, /updateFTWilliamsScheduleABrokerRows[\s\S]*?\/ftw\/schedule-a-broker-rows/, "Broker row edits must be validated and saved through the review API.");
assert.match(
  api,
  /updateFTWilliamsScheduleABrokerRows[\s\S]*?edited_index: editedIndex/,
  "Broker saves must identify the edited row so another invalid row cannot block incremental correction.",
);
assert.match(
  source,
  /Plan Registry[\s\S]*?One-time mapping needed/,
  "The technical fallback must show whether the permanent FT Williams plan mapping is confirmed.",
);
assert.match(
  source,
  /FT Williams Plan URL[\s\S]*?Paste the exact FT Williams plan page URL/,
  "A one-time plan mapping must accept the exact FT Williams plan URL instead of requiring users to extract browser IDs manually.",
);
assert.match(source, /onSaveReview\(included\.map/, "Complete-list approval sends the included edited roster and explicit review provenance.");
assert.match(source, /scheduleABrokersReady/, "Unconfirmed broker matches must lock FT Williams sending.");
assert.match(
  source,
  /const FTW_ORGANIZATION_CODE_OPTIONS[\s\S]*?value: "3", label: "Insurance agent or broker"/,
  "Broker organization codes must come from a labelled FT Williams option list.",
);
assert.match(
  source,
  /Organization code[\s\S]*?<select aria-label="Organization code" value=\{editItem\.row\.organization_code/,
  "The focused broker editor uses the labelled organization-code option list instead of free text.",
);
assert.doesNotMatch(
  source,
  /<label>Organization code<input/,
  "The broker editor must not allow arbitrary organization codes.",
);
assert.match(
  source,
  /Blank codes default to 3\. Existing codes are preserved\./,
  "The organization-code field must explain the customer's blank-code default.",
);
assert.match(
  source,
  /Will update FT Williams:.*→/,
  "Edited fields must clearly show the current and proposed FT Williams values.",
);
assert.match(
  source,
  /function FTWilliamsSendConfirmationModal/,
  "FT Williams sends must show a final change-and-preservation confirmation.",
);
assert.match(
  source,
  /review\.update_verification_success === true/,
  "The interface must require explicit read-back success before showing an FT Williams update as complete.",
);
assert.match(
  source,
  /const ftwReadyToSend = true;/,
  "Manual selection must remain available after an earlier verified update.",
);
assert.match(
  source,
  /FT Williams accepted the update/,
  "The interface must show vendor acceptance separately from read-back verification.",
);
assert.match(
  source,
  /Unchanged Schedule A records/,
  "The confirmation modal must keep unchanged Schedule A identities in a collapsed summary.",
);
assert.match(
  source,
  /Send and verify/,
  "The final FT Williams action must explain that read-back verification follows the send.",
);
assert.match(
  source,
  /onSend=\{requestFtwSend\}/,
  "Toolbar sends must open the confirmation step instead of writing immediately.",
);
assert.doesNotMatch(source, /Resolved · not sent to FTW/, "Unsupported FTW fields must not appear as successfully resolved updates.");
assert.match(
  source,
  /const ftwSendInFlightRef = useRef\(false\);/,
  "FT Williams sends need an immediate in-flight guard so rapid clicks cannot start duplicate requests.",
);
assert.match(
  source,
  /if \(!id \|\| ftwSendInFlightRef\.current\) return;[\s\S]*?ftwSendInFlightRef\.current = true;[\s\S]*?finally \{[\s\S]*?ftwSendInFlightRef\.current = false;/,
  "The duplicate-send guard must cover the complete FT Williams request lifecycle.",
);
assert.match(
  source,
  /const showFtwSendAction = true;/,
  "Manual send visibility must not depend on approval or previous verification.",
);
assert.match(
  source,
  /showFtwSendAction=\{showFtwSendAction\}[\s\S]*?onSend=\{requestFtwSend\}/,
  "The toolbar must receive approved-state send visibility and route sends through final confirmation.",
);
assert.match(
  source,
  /manual-ftw-send-toolbar[\s\S]*?Send to FT Williams/,
  "An approved filing must render the send button and let the backend enforce the final safety preflight.",
);
assert.match(
  source,
  /ftwReview\.current_query_complete !== false/,
  "Sending must remain locked when FT Williams returned only a partial current-data snapshot.",
);
assert.match(
  source,
  /review\?\.status === "UPDATE_UNKNOWN" \? "Verification required"/,
  "An ambiguous FT Williams response must be displayed as verification required.",
);
assert.match(
  source,
  /function isDecisionTabRow\(row: ReviewDecisionRow\) \{\s*return !row\.staged && isActionRequiredRow\(row\);/,
  "Decisions Needed excludes staged rows and retains the action-required check.",
);
assert.match(
  source,
  /\(filing\.jobs \|\| \[\]\)\.map/,
  "Older filing payloads without processing jobs must not crash the review page.",
);
assert.match(
  source,
  /\(filing\.audit_logs \|\| \[\]\)\.map/,
  "Older filing payloads without audit logs must not crash the review page.",
);
assert.match(
  source,
  /const latestJob = \(filing\.jobs \|\| \[\]\)\[0\];/,
  "Processing state must tolerate filing payloads without a jobs array.",
);
assert.match(
  source,
  /const status = filing\.status \|\| "UPLOADED";\s*const displayStatus = status\.replaceAll\("_", " "\);/,
  "Processing state must tolerate older filing payloads without a status value.",
);
assert.match(
  source,
  /isProcessing && !fields\.length \? \(\s*<ProcessingPanel filing=\{filing\} \/>\s*\) : filing\.status === "FAILED"[\s\S]*?<section className="approval-decision-table-shell approval-preview-shell"/,
  "The empty review workspace must be replaced by the dedicated progress experience while extraction is running.",
);
assert.match(
  source,
  /<section className="extraction-progress-shell card" role="status" aria-live="polite"/,
  "Extraction progress must be announced accessibly without interrupting the user.",
);
assert.match(
  source,
  /File received[\s\S]*Reading documents[\s\S]*Matching filing fields[\s\S]*Preparing review/,
  "The extraction experience must explain the full customer-facing processing journey.",
);
assert.match(
  source,
  /You can safely leave this page/,
  "The progress experience must reassure users that processing continues in the background.",
);
assert.match(
  source,
  /filing\.status === "FAILED" && !fields\.length \? \(\s*<ExtractionFailurePanel/,
  "A failed extraction without review fields must replace the empty workspace with a recovery experience.",
);
assert.match(
  source,
  /function ExtractionFailurePanel[\s\S]*?role="alert"[\s\S]*?onClick=\{onRetry\}[\s\S]*?Try extraction again/,
  "The extraction failure state must offer a clear retry action.",
);
assert.doesNotMatch(
  source,
  /This page refreshes automatically from MongoDB/,
  "Customer-facing progress copy must not expose internal database implementation details.",
);
assert.match(
  source,
  /const scheduleSelectionRequired = scheduleCandidates\.length > 0 && !ftwReview\?\.schedule_a_match;/,
  "Even one unmatched Schedule A candidate must require an explicit reviewer selection.",
);
assert.match(
  source,
  /title = "Document processing is in progress";/,
  "Processing guidance must take priority over approval-ready messaging.",
);
assert.doesNotMatch(
  source,
  /filing\.fields\.length|filing\.jobs\[0\]/,
  "Optional filing arrays must not be dereferenced without safe defaults.",
);
assert.match(
  source,
  /Technical details/,
  "Technical XML, logs, and fallback controls must be grouped in a hidden technical workspace.",
);

assert.match(
  source,
  /\{paginatedDisplayRows\.map\(\(row\) => \(/,
  "The filtered comparison must render inline with compact pagination.",
);
assert.match(
  source,
  /const reviewRowsPerPage = 8;/,
  "The main comparison must use the reference design's eight-row page size.",
);
assert.match(
  source,
  /onStepSelect=\{setActiveWorkflowStep\}/,
  "Workflow steps must open focused step details.",
);
assert.match(
  source,
  /function WorkflowDetailDialog/,
  "The filing workflow must provide focused, client-readable step dialogs.",
);
assert.match(
  source,
  /className={`workflow-status-pill workflow-status-pill-\$\{tone\}`}/,
  "Workflow dialogs must use the prototype's compact status pill instead of a full-width alert card.",
);
assert.match(
  source,
  /className="workflow-step-activity"/,
  "Workflow dialogs must explain progress through the prototype's activity list.",
);
assert.match(
  source,
  /className="workflow-schedule-select"/,
  "Schedule A selection must use the compact workflow selector shown in the prototype.",
);
assert.match(
  source,
  /textValue\(candidate\.score\)/,
  "The compact Schedule A selector must display the backend match score.",
);
assert.match(
  source,
  /workflow-schedule-recommended[^\n]*Recommended/,
  "The strongest Schedule A candidate must be visibly marked as recommended.",
);
assert.match(
  source,
  /candidate\.has_current_data/,
  "The compact Schedule A selector must display whether current FTW data was loaded.",
);
assert.match(
  source,
  /className="workflow-dialog-footer-note"/,
  "Workflow dialogs must keep contextual state in the quiet footer area.",
);
assert.match(
  source,
  /function WorkflowReviewCenter/,
  "The Review workflow modal must provide one focused review center.",
);
assert.match(
  source,
  /className="workflow-review-panel workflow-user-review-panel"/,
  "User review status must appear as a polished panel inside the Review modal.",
);
assert.match(
  source,
  /<FTWVerificationSummary review=\{review\} onReview=\{[\s\S]*?\} compact \/>/,
  "FT Williams verification must be embedded inside the Review modal.",
);
assert.match(
  source,
  /Verification results will appear here automatically after data is sent to FT Williams\./,
  "The Review modal must explain where post-send FTW verification will appear.",
);
assert.match(
  source,
  /function TechnicalReviewDrawer/,
  "FTW matching, processing logs, and XML must live in a hidden technical drawer.",
);
assert.match(
  source,
  /Keep Extracted/,
  "The extracted-source decision must use clear source language.",
);
assert.match(
  source,
  /Keep Current/,
  "The current FTW decision must use clear source language.",
);
assert.match(
  source,
  /className="field-review-value-card field-review-value-source"/,
  "The field review modal must visually distinguish the extracted source value.",
);
assert.match(
  source,
  /className="field-review-value-card field-review-value-proposed"/,
  "The field review modal must give the proposed FTW value a focused editing surface.",
);
assert.match(
  source,
  /className="field-review-insight-card field-review-confidence-card"/,
  "The field review modal must present confidence as a compact insight card.",
);
assert.match(
  source,
  /className="field-review-action-group field-review-primary-actions"/,
  "The field review modal must keep the primary save action visually separate from supporting actions.",
);
assert.match(
  source,
  /approval-workflow-source/,
  "The compact workflow must identify ShareFile and the FTW comparison source.",
);
assert.match(
  source,
  /className="proposed-cell"[\s\S]*?className="decision-actions"/,
  "Source decisions must render inside the Proposed To Send cell.",
);
assert.doesNotMatch(
  source,
  /<section className="approval-focus-layout">/,
  "The review table must fill the page rather than sit below oversized summary sections.",
);

assert.match(
  styles,
  /\.approval-workspace-page \.approval-decision-table td\s*\{[^}]*font-size:\s*12px;/,
  "Comparison rows must remain readable at normal browser zoom.",
);
assert.match(
  styles,
  /\.approval-workspace-page \.approval-table-wrap\s*\{[^}]*flex:\s*0 0 auto;[^}]*height:\s*auto;[^}]*max-height:\s*none;[^}]*min-height:\s*0;[^}]*overflow:\s*visible;/,
  "The comparison table must grow with its rows instead of squeezing into the remaining viewport.",
);
assert.doesNotMatch(
  styles,
  /\.approval-workspace-page \.approval-table-wrap\s*\{[^}]*clamp\(/,
  "The comparison table must not use a hard-coded viewport clamp that cuts short screens and wastes tall screens.",
);
assert.match(
  styles,
  /\.approval-workspace-page \.approval-decision-table td small\s*\{[^}]*color:\s*#46566b;[^}]*font-size:\s*10px;/,
  "Secondary field text must remain legible with sufficient contrast.",
);
assert.match(
  source,
  /className="workflow-schedule-menu"[\s\S]*?role="listbox"/,
  "Schedule A selection must use a contained listbox instead of a native popup that can escape the dialog.",
);
assert.doesNotMatch(source, /<select id="workflow-schedule-candidate"/, "The workflow dialog must not use the overflowing native Schedule A selector.");
assert.match(
  styles,
  /\.workflow-schedule-menu\s*\{[^}]*max-height:\s*\d+px;[^}]*overflow-y:\s*auto;[^}]*width:\s*100%;/,
  "The Schedule A listbox must stay inside the modal and scroll internally.",
);
assert.doesNotMatch(styles, /\.workflow-dialog\s*\{[^}]*overflow:\s*visible;/, "Workflow dialogs must contain their controls and decoration.");
assert.match(
  styles,
  /\.extraction-progress-shell\s*\{[^}]*flex:\s*1 1 auto;[^}]*min-height:\s*0;[^}]*overflow:\s*hidden;/,
  "The extraction progress screen must fill the available review viewport without creating page overflow.",
);
assert.match(
  styles,
  /\.extraction-progress-stages\s*\{[^}]*grid-template-columns:\s*repeat\(4, minmax\(0, 1fr\)\);/,
  "Desktop extraction progress must present the processing stages as one readable journey.",
);
assert.match(
  styles,
  /@media \(max-width:\s*720px\)[\s\S]*?\.extraction-progress-stages\s*\{[^}]*grid-template-columns:\s*1fr;/,
  "Extraction stages must stack cleanly on small screens.",
);
assert.match(
  styles,
  /@media \(max-width:\s*720px\)[\s\S]*?\.approval-workspace-page \.approval-workspace\s*\{[^}]*min-width:\s*0;[^}]*width:\s*100%;/,
  "The mobile workflow scroller must not force the extraction screen wider than the viewport.",
);
assert.match(
  styles,
  /@media \(prefers-reduced-motion:\s*reduce\)[\s\S]*?\.extraction-progress-spinner/,
  "Extraction animations must respect reduced-motion preferences.",
);
assert.match(
  styles,
  /\.workflow-review-panel > header strong\s*\{[^}]*font-size:\s*14px;/,
  "Review modal status cards must keep a clear visual hierarchy.",
);
assert.match(
  styles,
  /\.compact-table-search\s*\{[^}]*min-width:\s*180px;[^}]*overflow:\s*hidden;/,
  "The compact field search must keep its control inside the toolbar boundary.",
);
assert.match(
  styles,
  /\.compact-table-search input\s*\{[^}]*background:\s*transparent;[^}]*height:\s*100%;[^}]*min-height:\s*0;/,
  "The compact field search input must not inherit the full-size search height.",
);
assert.match(
  source,
  /aria-label="Schedule A broker rows"[\s\S]*?role="region"[\s\S]*?tabIndex=\{0\}/,
  "The broker-row scroll region must be keyboard accessible.",
);
assert.match(
  styles,
  /\.approval-workspace-page \.schedule-a-broker-table-wrap\s*\{[^}]*max-height:\s*none;[^}]*overflow:\s*visible;/,
  "Broker rows must remain accessible through natural page scrolling.",
);
assert.match(
  styles,
  /\.schedule-a-broker-table th\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0;/,
  "The broker table header must remain visible while its rows scroll.",
);
assert.match(
  source,
  /validation_status === "INVALID"[\s\S]*?Invalid FT Williams format/,
  "Invalid FT Williams values must use a specific status instead of appearing unsupported.",
);
assert.match(
  source,
  /validation-blocker-banner[\s\S]*?Correct or deselect affected values before sending/,
  "Validation errors must explain that only selected invalid values need correction.",
);
assert.match(
  source,
  /function FTWValidationBlockerBanner[\s\S]*?affect these values only[\s\S]*?Fix issue/,
  "A server-detected FT Williams blocker must remain visible with a direct Fix issue action.",
);
assert.match(
  source,
  /sendValidationNotice[\s\S]*?fieldLabel[\s\S]*?setSelectedFieldId/,
  "The blocking-issue banner must identify and open the affected field.",
);
assert.match(
  source,
  /Fields and broker rows needing correction[\s\S]*?fieldValidationBlockerRows\.map[\s\S]*?focusValidationIssue\(row\.fieldId, row\.label\)[\s\S]*?brokerValidationIssues\.map/,
  "Review status must list every locally identified blocker and link to its field or broker table.",
);
assert.match(source, /Shortened to the FT Williams field limit[\s\S]*?row\.shortenedProposal \|\| row\.proposed/);
assert.match(source, /data-label="New value">\{row\.shortenedProposal \|\| row\.proposed/);
assert.match(
  styles,
  /\.ftw-validation-blocker-banner\s*\{[\s\S]*?grid-template-columns:[^;]+;/,
  "The send-blocker banner must use a structured responsive layout.",
);
assert.match(
  source,
  /RETIRED_REVIEW_RULE_KEYS[\s\S]*?form_5500_part_i_2a_plan_administrator_name[\s\S]*?isRetiredReviewField/,
  "Plan Administrator Name must be removed from existing and future review tables.",
);
assert.match(
  source,
  /Not updated\. Sent:[\s\S]*?FT Williams returned:/,
  "Failed verification must show the sent and returned FT Williams values.",
);
assert.match(
  source,
  /function FTWEditabilityBanner[\s\S]*?Send disabled:[\s\S]*?Unlock the filing or use Amend Filing[\s\S]*?Open FT Williams[\s\S]*?Refresh status/,
  "A locked FT Williams filing must show the exact reason and recovery actions beside the disabled send flow.",
);
assert.match(
  source,
  /ftwReview\?\.ftw_editable === false[\s\S]*?<FTWEditabilityBanner/,
  "The FT Williams editability warning must be visible on the main review screen, not hidden in technical details.",
);
assert.match(
  styles,
  /\.ftw-editability-banner\s*\{[\s\S]*?grid-template-columns:[^;]+;/,
  "The FT Williams editability warning must use a structured responsive layout.",
);
assert.doesNotMatch(
  source,
  /disabled=\{busy \|\| approvalBlocked\}/,
  "Approval actions must stay clickable when unresolved validation issues exist.",
);
assert.match(
  source,
  /manual-ftw-send-toolbar[\s\S]*?disabled=\{reviewInteractionBusy \|\| Boolean\(filing\.automation_validation_run_id\)\}[\s\S]*?onClick=\{requestFtwSend\}[\s\S]*?Send to FT Williams/,
  "The Send action stays available for review exceptions, but an active request or evaluation-only hold must disable dispatch.",
);
assert.match(
  source,
  /<div className="approve-confirm-body">[\s\S]*?approve-confirm-table-wrap[\s\S]*?<\/div>\s*<footer className="approve-confirm-actions">/,
  "The FT Williams confirmation content must scroll independently from its persistent actions.",
);
assert.match(
  styles,
  /\.ftw-send-confirm-modal\s*\{[\s\S]*?grid-template-rows:\s*auto minmax\(0, 1fr\) auto;/,
  "The FT Williams confirmation must reserve responsive rows for its header, content, and footer.",
);
assert.match(
  styles,
  /\.approve-confirm-body\s*\{[\s\S]*?overflow-y:\s*auto;/,
  "Long FT Williams confirmation content must scroll inside the dialog.",
);
assert.match(
  styles,
  /@media \(max-width: 600px\)[\s\S]*?\.ftw-send-confirm-modal\s*\{[\s\S]*?height:\s*100dvh;/,
  "The FT Williams confirmation must become a usable full-screen dialog on phones.",
);
assert.match(
  source,
  /placeholder=\{expectedFormat \|\| "Enter the FT Williams value"\}/,
  "Field editing must show the expected FT Williams format.",
);
assert.match(
  source,
  /Use default \(3\)/,
  "Broker organization codes must offer the customer's explicit default.",
);
assert.match(
  source,
  /commission === null \|\| fees === null/,
  "Broker rows must be validated before save.",
);
assert.match(
  source,
  /City contains street, state, or ZIP data/,
  "Broker review must explain when address fragments leak into the city field.",
);
assert.match(
  source,
  /onClick=\{event => beginEdit[\s\S]*?role="alert"/,
  "Invalid broker rows must show a clear row-level error and direct fix action.",
);
assert.match(
  source,
  /nextAction === "LOGIN_TO_FTW"[\s\S]*?onClick=\{onRetry\}[\s\S]*?Retry automation[\s\S]*?onClick=\{onOpenBringForward\}[\s\S]*?Open FTW/,
  "A refreshed automation login must offer Retry without removing the manual FT Williams fallback.",
);

assert.doesNotMatch(source, /Approve Filing|Approve filing|ApprovalConfirmationModal|UnapproveConfirmationModal|key: "APPROVAL"/, "Manual approval controls and workflow stage must be removed.");
assert.match(source, /selected_field_ids: selectedSendFieldIds[\s\S]*?include_broker_updates: includeSendBrokerUpdates/, "Sending must serialize the explicit field and broker selections.");
assert.match(source, /aria-label=\{`Send \$\{row.label\}`\}[\s\S]*?onToggleField/, "Clients must be able to deselect individual outgoing fields.");
assert.match(source, /Other fields needing a decision stay unchanged/, "Unrelated unresolved values must be clearly excluded from manual sending.");
assert.match(styles, /\.ftw-send-confirm-modal \.approve-confirm-body\s*\{[\s\S]*?grid-auto-rows:\s*max-content;/, "Short screens must not compress field selection rows under the table header.");
assert.match(styles, /\.ftw-send-confirm-modal \.approve-confirm-table-wrap\s*\{[\s\S]*?order:\s*-2;/, "Field selection must remain the first confirmation content.");
assert.match(source, /needsDecisionCount=\{actionRequiredCount\}/, "A verified partial send must not hide remaining review items.");
console.log("Guided filing review workflow passed.");
