import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as icons from "lucide-react";
import ts from "typescript";

const transpile = (source) => ts.transpileModule(source, { compilerOptions: {
  jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
} }).outputText;
const helper = await readFile(new URL("../src/sentExtractionWarnings.ts", import.meta.url), "utf8");
const exports = {};
runInNewContext(transpile(helper), { exports });
const { sentExtractionWarnings } = exports;
const result = { field_id: "people", tag: "PersonsCovered", form_type: "SCHEDULE_A", label: "Persons covered", source_value: "128", sent_value: "128", returned_value: "128", status: "VERIFIED" };
const field = { field_id: "people", ftw_tag: "PersonsCovered", form_type: "SCHEDULE_A", proposed_value: "128", confidence: 0.5, processing_warnings: ["Source page/text is unavailable; accepted under the single-value policy, not source-verified."] };
const review = { fields: [field], update_results: [result], status: "UPDATE_SENT", update_progress: "COMPLETE", update_verification_attempted: true, update_verification_success: true, update_attempted_count: 1, update_confirmed_count: 1, update_remaining_count: 0, update_access_status: "GRANTED", decision_required_count: 0 };
assert.equal(sentExtractionWarnings(result, review).length, 2);
for (const status of ["NEEDS_CORRECTION", "PENDING", "FAILED"]) {
  assert.equal(sentExtractionWarnings({ ...result, status }, review).length, 0, "Unconfirmed/failed writes must not claim sent with warning.");
}
assert.equal(sentExtractionWarnings(result, { fields: [] }).length, 0);
assert.equal(sentExtractionWarnings(result, { fields: [field, field] }).length, 0);
assert.equal(sentExtractionWarnings(result, { fields: [{ ...field, field_id: "another" }] }).length, 0);
assert.equal(sentExtractionWarnings(result, { fields: [{ ...field, proposed_value: "129" }] }).length, 0, "New proposal warnings must not attach to an older receipt.");
assert.equal(sentExtractionWarnings({ ...result, field_id: null }, review).length, 2);
assert.equal(sentExtractionWarnings({ ...result, field_id: null, form_type: null }, review).length, 0);
assert.equal(sentExtractionWarnings(result, { fields: [{ ...field, confidence: 0.99, processing_warnings: [] }] }).length, 0);
assert.equal(sentExtractionWarnings(result, { fields: [{ ...field, confidence: 0.99, processing_warnings: ["Schedule A value takes priority over worksheet value; worksheet difference does not require approval."] }] }).length, 0);
const zero = { ...result, source_value: "0", sent_value: "0", returned_value: "0" };
assert.equal(sentExtractionWarnings(zero, { fields: [{ ...field, proposed_value: "0" }] }).length, 2, "A sent zero is still a value.");
assert.equal(sentExtractionWarnings({ ...result, sent_value: "128.00" }, review).length, 2, "Use persisted source value when wire formatting differs.");
assert.equal(sentExtractionWarnings({ ...result, source_value: undefined, sent_value: "128.00" }, { fields: [{ ...field, validation_normalized_value: "128.00" }] }).length, 2);

const source = await readFile(new URL("../src/pages/FilingReviewPage.tsx", import.meta.url), "utf8");
const ast = ts.createSourceFile("review.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const names = ["SentExtractionWarning", "verificationResultDetail", "FTWVerificationSummary", "WorkflowDetailDialog", "WorkflowStatus", "WorkflowActivity", "FTWUpdateSuccessNotice", "ftwReceiptActionLabel", "isVerifiedFTWilliamsUpdate", "isVerifiedFTWilliamsSubmission"];
const functions = ast.statements.filter((node) => ts.isFunctionDeclaration(node) && names.includes(node.name?.text));
const components = runInNewContext(`${transpile(functions.map((node) => node.getText(ast)).join("\n"))}\n({${names.join(",")}})`, {
  React, ...icons, sentExtractionWarnings, useRef: React.useRef, useState: React.useState,
  useDialogFocus() {}, textValue: (v) => v == null ? "" : String(v), scheduleACreationIdentity: () => ({}),
  formatScheduleAMatch: () => "", ftwEditCheckOutcome: () => null, ftwPlanPageUrl: () => null,
});
function deepFreeze(value) { Object.freeze(value); Object.values(value).forEach((v) => { if (v && typeof v === "object" && !Object.isFrozen(v)) deepFreeze(v); }); return value; }
const before = JSON.stringify(review);
deepFreeze(review);
const render = (name, props) => renderToStaticMarkup(React.createElement(components[name], props));
const markup = [
  render("FTWVerificationSummary", { review, compact: true }),
  render("FTWVerificationSummary", { review }),
  render("FTWUpdateSuccessNotice", { review, reviewNoteCount: 1 }),
  render("WorkflowDetailDialog", { filing: { file_name: "QA.pdf", ftw_review: review }, step: "FTW_UPDATE", scheduleCandidates: [], actionRequiredCount: 0, foundCount: 1, totalFields: 1, willUpdateCount: 0 }),
];
for (const html of markup) {
  assert.match(html, /class="sent-extraction-warning"/);
  assert.match(html, />Low confidence<\/span>/);
  assert.match(html, /aria-label="Low confidence\./);
  assert.doesNotMatch(html, /Sent with extraction warning/);
  assert.match(html, /title="Source page\/text is unavailable/);
  assert.match(html, /tabindex="0"/);
  assert.match(html, /No action is required/);
  assert.doesNotMatch(html, /Review remaining fields|verification needs attention/);
}
assert.equal(JSON.stringify(review), before, "Displaying warnings cannot change fields, counts, statuses, payloads or completion.");
assert.equal(components.isVerifiedFTWilliamsUpdate(review), true);
assert.equal(render("SentExtractionWarning", { result, review: { fields: [{ ...field, confidence: 1, processing_warnings: [] }] } }), "");
assert.equal(render("SentExtractionWarning", { result: { ...result, status: "NEEDS_CORRECTION" }, review }), "");
console.log("Sent extraction warning: matching, verified-only display, accessibility and unchanged automation state passed.");
