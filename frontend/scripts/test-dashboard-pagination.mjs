import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { runInNewContext } from "node:vm";
import ts from "typescript";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { JSDOM } from "jsdom";

const require = createRequire(import.meta.url);
const dom = new JSDOM('<div id="root"></div>', { url: "https://dashboard.test/" });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const calls = [];
const companyCalls = [];
let fail = false;
const date = "2026-12-07T10:00:00Z";
const summary = { filing_count: 2, completed: 0, failed: 0, needs_review: 2, ready: 0,
  processing: 0, measured: 2, found: 70, field_total: 70, plans: ["12-3456789 / 501"],
  decisions: 1, blocked: 0, latest_created_at: date, automation_active: false };
const api = {
  async getDashboardPage(params, signal) {
    calls.push({ params: new URLSearchParams(params), signal });
    if (fail) throw Error("Test network failure");
    const page = Number(params.get("page"));
    const limit = Number(params.get("page_size"));
    return { companies: Array.from({ length: Math.min(limit, 60 - (page - 1) * limit) }, (_, n) => ({
      key: `key-${(page - 1) * limit + n}`, name: `Company ${(page - 1) * limit + n}`, summary })),
      page, page_size: limit, total_companies: 60, total_filings: 120,
      totals: { companies: 60, filings: 120, needs_review: 60, ready_to_send: 0 }, updated_at: date };
  },
  async getDashboardCompany(params, signal) {
    companyCalls.push({ params: new URLSearchParams(params), signal });
    return [{ id: "filing-1", file_name: "Lazy policy.pdf", created_at: date, status: "NEEDS_REVIEW",
      dashboard_client_name: "Company 0", dashboard_client_group_key: "key-0", automation_status: "ACTION_NEEDED",
      review_field_count: 35, found_field_count: 35, package_documents: [] }];
  },
};
const element = (props) => React.createElement("span", null, props.children || props.label || "");
const mocks = {
  "../api": api,
  "../router": { Link: (props) => React.createElement("a", { href: props.to }, props.children) },
  "lucide-react": new Proxy({}, { get: () => element }),
  "../ui/Loading": { InlineLoader: element, Skeleton: element },
  "../ui/StatusBadge": { StatusBadge: element },
  "../ui/useDialogFocus": { useDialogFocus: () => {} },
  "../ui/ftWilliamsNotificationStore": { useFTWilliamsFailures: () => ({ data: { total: 0 }, updatedAt: date }) },
  "../utils": { formatFilingDisplayName: (s) => s, percent: (n) => `${Math.round(n * 100)}%` },
};
const source = await readFile(new URL("../src/pages/DashboardPage.tsx", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS,
  target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText;
const exports = {};
runInNewContext(code, { exports, require: (name) => mocks[name] || require(name),
  window: dom.window, document: dom.window.document, URLSearchParams, console, Set, Map, Date, AbortController, Error });
const root = createRoot(document.getElementById("root"));
await act(async () => { root.render(React.createElement(exports.DashboardPage)); });
assert.equal(calls.length, 1);
assert.equal(calls[0].params.get("page_size"), "25");
assert.equal(document.querySelectorAll(".dashboard-company-row").length, 25);
assert.equal(companyCalls.length, 0, "Collapsed company summaries must not fetch filing rows");
assert.match(document.body.textContent, /60 companies · 120 filings/);
assert.deepEqual([...document.querySelectorAll('.dashboard-kpi small')].map((el) => el.textContent),
  ['FT Williams Failed', 'Needs Review', 'Ready to Send', 'Total Filings'],
  'The actual rendered overview must put failures and reviews first, totals last.');
assert.deepEqual([...document.querySelectorAll('.dashboard-kpi strong')].map((el) => el.textContent),
  ['0', '60', '0', '120'], 'Reordering must retain the correct source for each count.');

await act(async () => { document.querySelector(".dashboard-company-toggle").click(); });
assert.equal(companyCalls.length, 1);
assert.equal(companyCalls[0].params.get("company_key"), "key-0");
assert.match(document.body.textContent, /Lazy policy.pdf/);

const next = [...document.querySelectorAll("button")].find((b) => b.textContent.trim() === "Next");
await act(async () => next.click());
assert.equal(calls.at(-1).params.get("page"), "2");
assert.match(document.body.textContent, /Company 25/);
assert.equal(companyCalls.length, 1, "Page two must not fetch collapsed rows");

const show = [...document.querySelectorAll(".filter-dropdown-trigger")].find((b) => b.textContent.includes("Show"));
await act(async () => show.click());
await act(async () => [...document.querySelectorAll(".filter-dropdown-menu button")].find((b) => b.textContent.trim() === "50").click());
assert.equal(calls.at(-1).params.get("page_size"), "50");
assert.equal(calls.at(-1).params.get("page"), "1");
assert.equal(document.querySelectorAll(".dashboard-company-row").length, 50);

fail = true;
await act(async () => [...document.querySelectorAll("button")].find((b) => b.textContent.trim() === "Next").click());
assert.match(document.body.textContent, /Test network failure/);
assert.equal(document.querySelectorAll(".dashboard-company-row").length, 50, "Refresh failure must preserve existing rows");
assert.ok([...document.querySelectorAll("button")].some((b) => b.textContent === "Retry"));
await act(async () => root.unmount());
assert.ok(calls.every((c) => c.signal.aborted), "Obsolete requests must be cancelled");
dom.window.close();
console.log("Dashboard runtime pagination, lazy rows, global totals, cancellation and retry checks passed.");
