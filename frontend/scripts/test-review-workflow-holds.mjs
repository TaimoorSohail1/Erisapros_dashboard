import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createRoot } from "react-dom/client";
import { act } from "react";
import { JSDOM } from "jsdom";
import * as icons from "lucide-react";
import ts from "typescript";

const source = await readFile(new URL("../src/pages/FilingReviewPage.tsx", import.meta.url), "utf8");
const ast = ts.createSourceFile("review.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const names = ["isVerifiedNoChange", "automationNeedsNoOperatorAction", "ScheduleAGroupOverview", "brokerRowValidationIssues", "AutomationWorkflowNotice", "PlanYearConflictPanel", "localAgentStatusLabel", "uniqueAutomationReasonLabels", "reviewBlockingFields", "groupForComparison", "reviewedStatusLabel", "isActionRequiredRow", "isDecisionTabRow", "ReviewDecisionTableRow"];
const declarations = [];
function collect(node) {
  if (ts.isFunctionDeclaration(node) && names.includes(node.name?.text)) declarations.push(node);
  else ts.forEachChild(node, collect);
}
collect(ast);
const runtime = ts.transpileModule(declarations.map((s) => s.getText(ast)).join("\n"), {
  compilerOptions: { jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
}).outputText;
const context = {
  formatFilingDisplayName: (name) => name,
  React, ...icons, planYearConflictRequired: true, actionRequiredRows: [], brokerActionRequiredCount: 1,
  Link: ({ to, children, ...props }) => React.createElement("a", { href: to, ...props }, children),
  needsDecisionRows: [], stagedRowCount: 0, brokerUpdatesPending: false,
  setActiveTab() {}, setStatusFilter() {}, setPriorityFilter() {}, setSectionFilter() {},
  setFormFilter() {}, setContractTypeFilter() {},
};
const api = runInNewContext(`${runtime}\n({ ${names.join(",")} })`, context);
for (const status of ["PROCESSING", "BRING_FORWARD_REQUIRED", "SAFE_TO_SEND"]) {
  assert.equal(api.automationNeedsNoOperatorAction({automation_status: status,
    automation_next_action: "VALIDATION_ONLY", automation_validation_run_id: "held-run"}, 0), false,
  "A suppressed validation run must expose its comparison instead of claiming that sending is running.");
}
assert.equal(api.automationNeedsNoOperatorAction({automation_status: "PROCESSING"}, 1), false,
  "Visible broker or workflow holds cannot be hidden behind a processing summary.");
assert.equal(api.automationNeedsNoOperatorAction({automation_status: "BRING_FORWARD_REQUIRED",
  automation_next_action: "CONFIRM_BRING_FORWARD"}), false);
assert.equal(api.automationNeedsNoOperatorAction({automation_status: "BRING_FORWARD_REQUIRED",
  automation_next_action: "AUTOMATE_BRING_FORWARD"}), true);
assert.equal(api.automationNeedsNoOperatorAction({automation_status: "SAFE_TO_SEND",
  automation_next_action: "AUTO_SEND"}), true);
assert.equal(api.automationNeedsNoOperatorAction({automation_status: "COMPLETED",
  automation_validation_run_id: "held-run"}), true, "An existing verified completion remains available.");
const groupOverview = renderToStaticMarkup(React.createElement(api.ScheduleAGroupOverview, {
  filing: { file_name: "Separate policies.pdf", automation_validation_run_id: "held-run", schedule_a_groups: [
    { filing_id: "eligible", label: "Life", pages: [1, 2], ready: true, decision_required_count: 0, automation_status: "SAFE_TO_SEND", automation_reasons: [] },
    { filing_id: "conflict", label: "Disability", pages: [3, 4], ready: true, decision_required_count: 1, automation_status: "ACTION_NEEDED", automation_reasons: ["Policy date conflict"] },
  ] }, busy: false, onRefresh() {}, toast: null,
}));
assert.match(groupOverview, /href="\/filings\/eligible"/);
assert.match(groupOverview, /href="\/filings\/conflict"/);
assert.match(groupOverview, /Ready/);
assert.match(groupOverview, /Needs attention/);
assert.match(groupOverview, /Policy date conflict/);
assert.match(groupOverview, /Validation only/);
assert.doesNotMatch(groupOverview, /Send to FT Williams|>Approve</, "A combined upload must not expose a combined send or approval.");
const row = {
  name: "TEST BROKER", organization_code: "3", zip_code: "50398", decision: "REVIEW_REQUIRED",
  validation_results: [{ validator: "source_zip_shape", status: "ERROR", reason: "Printed ZIP is incomplete." }],
};
assert.ok(api.brokerRowValidationIssues(row).includes("Printed ZIP is incomplete."), "Saved source holds must be visible even when the edited ZIP has valid shape.");
assert.equal(api.brokerRowValidationIssues(row, false).length, 0, "The draft must allow an explicit valid correction to be saved.");
assert.ok(api.brokerRowValidationIssues({ ...row, zip_code: "50398-900" }, false).length > 0);
assert.ok(api.brokerRowValidationIssues({ ...row, validation_results: [] }).length > 0, "An unexplained REVIEW_REQUIRED decision must not disappear.");
assert.equal(api.brokerRowValidationIssues({ ...row, decision: "UNASSESSED", validation_results: [] }).length, 0);
for (const code of ['03', '0', '9', '']) {
  assert.equal(api.brokerRowValidationIssues({ ...row, decision: 'AUTOMATIC', organization_code: code, validation_results: [] }).length, 0,
    'A valid source code or configured blank default must not add a browser-only hold.');
}
assert.ok(api.brokerRowValidationIssues({ ...row, decision: 'AUTOMATIC', organization_code: 'ABC', validation_results: [] }).length);

let actions = [];
const notice = renderToStaticMarkup(React.createElement(api.AutomationWorkflowNotice, {
  filing: { automation_status: "ACTION_NEEDED", automation_next_action: "RESOLVE_ISSUES", status: "FAILED" },
  decisionLabels: ["Plan year selection", "Broker: TEST BROKER"], onReview: () => actions.push("review"), localAgentStatus: null,
}));
assert.match(notice, /2 decisions need your attention/);
assert.match(notice, /Review decisions/);
assert.doesNotMatch(notice, /2 fields/);
const validationNotice = renderToStaticMarkup(React.createElement(api.AutomationWorkflowNotice, {
  filing: { automation_status: "SAFE_TO_SEND", automation_next_action: "VALIDATION_ONLY", automation_validation_run_id: "test-run" },
  decisionLabels: [], onReview: () => actions.push("review"), localAgentStatus: null,
}));
assert.match(validationNotice, /Validation only/);
assert.match(validationNotice, /FT Williams updates are suppressed/);
assert.doesNotMatch(validationNotice, /Ready to update FT Williams/);
  const brokerHeldNotice = renderToStaticMarkup(React.createElement(api.AutomationWorkflowNotice, {
    filing: {automation_status: "ACTION_NEEDED", automation_next_action: "RESOLVE_ISSUES",
      automation_reasons: ["A complete broker list requires verification."]},
    decisionLabels: [], onReview: () => {}, localAgentStatus: null,
  }));
  assert.doesNotMatch(brokerHeldNotice, /Ready to update FT Williams/);
  assert.match(brokerHeldNotice, /broker list/i);
  assert.match(brokerHeldNotice, /Review decisions/);
const panel = renderToStaticMarkup(React.createElement(api.PlanYearConflictPanel, {
  conflict: { worksheet_begin: "01/01/2025", ftw_form_begin: "10/01/2025" },
  busy: false, onResolve: (value) => actions.push(value),
}));
assert.match(panel, /01\/01\/2025/);
assert.match(panel, /10\/01\/2025/);
assert.match(panel, /Use worksheet dates/);
assert.match(panel, /Keep FT Williams dates/);
assert.match(panel, /every attached Schedule A/);
assert.equal(actions.length, 0, "Displaying decisions must never select dates or send a filing.");

const sourceHold = {
  field_id: "qa-withheld-premium", label: "10a. Total premiums", form_type: "SCHEDULE_A",
  extracted_value: "173,344.57", proposed_value: "", current_value: "",
  extraction_status: "LOW_CONFIDENCE", decision: "BLOCKED", validation_status: "REVIEW_REQUIRED",
  validation_blocking: true, update_included: false, changed: false,
};
assert.equal(api.groupForComparison(sourceHold), "NEEDS_DECISION");
assert.equal(api.reviewedStatusLabel("NEEDS_DECISION", undefined, sourceHold), "Needs review");
const heldRow = renderToStaticMarkup(React.createElement(api.ReviewDecisionTableRow, {
  row: {fieldId: sourceHold.field_id, label: sourceHold.label, formLabel: "Schedule A", section: "Premiums",
    extracted: sourceHold.extracted_value, proposed: "", currentFtw: "", group: "NEEDS_DECISION",
    statusLabel: "Needs review", issue: "Confirm the premium classification before sending."},
  selected: false, onAccept() { throw Error("Rendering must not confirm an extraction"); },
  onInspect() {}, onKeepFtw() {},
}));
assert.match(heldRow, /173,344.57/);
assert.match(heldRow, /Needs review/);
assert.match(heldRow, /Confirm the premium classification/);
assert.match(heldRow, /Keep Extracted/);
assert.match(heldRow, /No proposed value/);
const staged = {...sourceHold, staged_value: sourceHold.extracted_value};
assert.equal(api.groupForComparison(staged), "WILL_UPDATE");
assert.equal(api.reviewedStatusLabel("WILL_UPDATE", undefined, staged), "Staged · review before sending");
assert.equal(api.isDecisionTabRow({staged: true, decision: "BLOCKED"}), false);
assert.equal(api.isActionRequiredRow({staged: true, decision: "BLOCKED", validationBlocking: true}), true);

// Exercise the actual controls and navigation using a local DOM, without API calls.
const dom = new JSDOM("<div id='root'></div><section id='plan-year-conflict'></section><section id='schedule-a-broker-rows'></section><section id='filing-review-table'></section>");
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
context.window = { requestAnimationFrame: (callback) => callback() };
const destinations = [];
context.document = { getElementById: (id) => ({ scrollIntoView: () => destinations.push(id) }) };
api.reviewBlockingFields();
assert.equal(destinations.at(-1), "plan-year-conflict");
context.planYearConflictRequired = false;
api.reviewBlockingFields();
assert.equal(destinations.at(-1), "schedule-a-broker-rows");
context.actionRequiredRows = [{ label: "Premium" }];
api.reviewBlockingFields();
assert.equal(destinations.at(-1), "filing-review-table");
context.actionRequiredRows = [];
context.brokerActionRequiredCount = 0;
context.brokerUpdatesPending = true;
api.reviewBlockingFields();
assert.equal(destinations.at(-1), "schedule-a-broker-rows", "A workflow prerequisite must reveal pending verified broker writes even with zero scalar decisions.");
const root = createRoot(document.getElementById("root"));
const props = { conflict: { worksheet_begin: "01/01/2025", ftw_form_begin: "10/01/2025" }, onResolve: (value) => actions.push(value) };
await act(async () => root.render(React.createElement(api.PlanYearConflictPanel, { ...props, busy: true })));
await act(async () => document.querySelector("button").click());
assert.equal(actions.length, 0, "Busy controls must not resolve a decision.");
await act(async () => root.render(React.createElement(api.PlanYearConflictPanel, { ...props, busy: false })));
await act(async () => document.querySelectorAll("button")[1].click());
assert.deepEqual(actions, ["KEEP_FTW"], "Only the explicitly selected period should be submitted.");
await act(async () => root.unmount());
dom.window.close();

// Assert the real page places date controls outside the optional status drawer.
let inlineDatePanel = false;
function visit(node, inDrawer = false) {
  if (ts.isJsxElement(node)) {
    inDrawer ||= node.openingElement.tagName.getText(ast) === "ReviewStatusDrawer";
  }
  if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(ast) === "PlanYearConflictPanel") {
    assert.equal(inDrawer, false, "The pending date decision must not be hidden in a closed drawer.");
    inlineDatePanel = true;
  }
  ts.forEachChild(node, (child) => visit(child, inDrawer));
}
visit(ast);
assert.ok(inlineDatePanel);
assert.match(source, /onResolve=\{reviewBlockingFields\}/, "Resolve must use the same workflow-aware navigation as the main review action.");
console.log("Review workflow and source-hold regressions passed.");
