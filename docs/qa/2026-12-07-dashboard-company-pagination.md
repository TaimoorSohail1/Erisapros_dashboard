# Company pagination and lazy filing rows

The old dashboard downloaded every filing before applying Show 25/50. The
dashboard now requests company summaries through `/filings/dashboard`, with
server-side search, status, contract, lifecycle and date filtering. Expanding
a company requests compact filing rows from `/filings/dashboard/company`.
The existing `/filings` response remains compatible for other consumers.

Company pages do not split a company's matching filings. Counts and KPI totals
are computed across their intended full scopes. Canonical ShareFile company
identity and existing automation-priority ordering are preserved; ties have a
stable key. Detail responses exclude source, extraction and XML payloads.

Obsolete requests are aborted. Refreshes preserve displayed summaries and
filings, including on failure, and display a retry action. Expanding many
companies uses at most four concurrent requests. A five-second server cache
coalesces compact dashboard reads only; it never authorizes FTW sends or caches
source verification. Dashboard deletion invalidates the local read snapshot.

## Local validation

- Eight backend tests cover pagination, global search/totals, hidden sources,
  stable ties, compact data, HTTP route validation, and concurrent reads.
- A React/DOM runtime test covers Show 25/50, navigation, lazy expansion,
  global totals, refresh failure, retry visibility and cancellation.
- Dashboard, review, shared polling, Field Rules, ShareFile and FTW Agent UI
  checks passed, along with the production build and built-app rendering.
- Full working-tree backend suite: 3,551 passed, 3 skipped, 324 subtests with
  `python -m pytest -o asyncio_mode=auto -q`. This includes pending premium
  work; exact candidate-image tests remain a separate release gate.

## Live validation required

Record deployed commit, backend health, frontend asset hashes, and measured
fresh-load timings for both page sizes. Target p95 at most three seconds over
20 loads per size. Verify all-company filtering, page two, expansion, counts,
and refresh behavior. No production timing or completed release is claimed by
this local validation note. Automation settings remain unchanged.
