// Local-only fixture: real dashboard, synthetic responses, no remote requests or writes.
import ReactDOM from "react-dom/client";
import { DashboardPage } from "../src/pages/DashboardPage";
import { AppShell } from "../src/ui/AppShell";
import "../src/styles.css";

const scenario = new URLSearchParams(location.search).get("scenario") || "normal";
const empty = scenario === "empty";
history.replaceState(null, "", "/");
window.fetch = async (input, options = {}) => {
  if (options.method && options.method !== "GET") return new Response("Read-only QA", { status: 400 });
  if (scenario === "loading") return new Promise<Response>(() => {});
  const url = String(input);
  const payload = url.includes("failure-notifications") ? { total: empty ? 0 : 2, items: [], counts: { active: empty ? 0 : 2 } }
    : url.includes("/filings/dashboard") ? {
      companies: empty ? [] : [{ key: "example", name: "Example Company", summary: {
        filing_count: 3, completed: 1, failed: 1, needs_review: 1, ready: 0, processing: 0,
        measured: 3, found: 90, field_total: 96, plans: ["12-3456789 / 501"], decisions: 2,
        blocked: 0, latest_created_at: "2026-12-08T10:00:00Z", automation_active: false,
      } }],
      page: 1, page_size: 25, total_companies: empty ? 0 : 65, total_filings: empty ? 0 : 213,
      totals: { companies: empty ? 0 : 65, filings: empty ? 0 : 213, needs_review: empty ? 0 : 99, ready_to_send: empty ? 0 : 26 },
      updated_at: "2026-12-08T10:00:00Z",
    } : {};
  return new Response(JSON.stringify(payload), { headers: { "Content-Type": "application/json" } });
};
ReactDOM.createRoot(document.getElementById("root")!).render(<AppShell><DashboardPage /></AppShell>);
