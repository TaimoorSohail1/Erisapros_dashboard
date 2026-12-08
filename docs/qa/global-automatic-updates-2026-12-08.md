# Global automatic updates: review and validation

Status: shared policy and follow-up fixes are live. Frozen first-50 browser
validation is complete. This does not claim all selected filings are resolved:
genuine conflicts and separate prerequisites remain visible.

## Live behavior

The shared policy selects Schedule A over a worksheet for equivalent fields,
compares the selected value with current FT Williams, and requires an ordinary
field decision only for a meaningful current-value conflict. Blank extraction
preserves current data; matching values do not write; zero remains a value.
Low confidence and missing corroboration remain warnings. Invalid formats and
unconfirmed destinations remain separate prerequisites.

Broker updates use extracted values without amount-conflict approval. They merge
into a fresh vendor roster, preserve unmentioned current entries and vendor
attributes, add identifiable recipients, and skip unusable or ambiguous rows.
Recipient fields 3a–3e have one structured owner and do not appear in ordinary
review or active Field Rules. Part III financial fields remain separate.

Independent updates proceed while unrelated conflicts or Schedule A target/type
prerequisites remain pending. Coupled identity/year changes remain protected.
Readback verifies submitted values; partial writes cannot claim full completion.
No account restrictions, automation settings, Bring Forward permissions or
Question 11 behavior were changed.

## Initial automated evidence

- Full backend pytest run: 3,636 passed, 327 subtests passed, three skipped.
  One existing GroundX SDK deprecation warning. No failures.
- Additional Schedule A reference-source matrix: all five equivalent reference
  fields against blank, matching and conflicting current values; 15 added cases
  passed in the 39-test global-policy run.
- Final focused run of the global-policy and real send/readback integration
  modules: 44 passed on the committed implementation.
- Real prepare/send/readback integration tests use a deterministic vendor
  boundary, not production FTW. They cover merge preservation, legacy scalar
  fallback, idempotence, long recipient names, actual automation with an unrelated
  conflict, and a Form 5500-only write with an unmatched Schedule A destination.
- Review, dashboard, Field Rules, ShareFile, FTW Agent and polling tests passed.
- Frontend production build and built-app smoke test passed. The existing bundle
  size advisory remains; dashboard performance work is outside this change.
- `git diff --check` passed.
- Root `npm run check` passed, including typecheck, build, smoke, compileall and
  unittest discovery (1,252 tests, three skips). Its full output is retained in
  the local release log.

Test changes replace old approval-policy expectations with the agreed behavior.
They retain actual source-proof assertions, invalid-format checks, manual choices,
destination identity, current-data race checks, leases and vendor readback.

## Frozen first-50 replay

The frozen scope contains 50 unique company keys, 304 root filings and 17 nested
Schedule A views: 321 records in total. The baseline includes 17,485 extracted
fields. Snapshot SHA-256:

`42851ff7d1df74a55bba1220e5f80ecbf62ea3702bd4e1adbada35950ad60da1`

Read-only replay completed with zero replay errors. Company summaries are joined
by frozen company key, not display name. All 321 records belong to the 50 keys.

| Offline measure | Result |
| --- | ---: |
| Recorded decisions across all views, before / after | 470 / 271 |
| Decisions excluding completed records and grouping overviews, before / after | 466 / 267 |
| Active filing views | 229 |
| Active views predicted safe to send | 156 |
| Active views still requiring action | 55 |
| Active views outside the existing automation allowlist | 11 |
| Active views requiring Bring Forward | 2 |
| Active views predicted already matching / usable processing complete | 5 |
| Completed records preserved read-only | 87 |
| Grouping overview records | 5 |

These are offline predictions using stored current data and captured runtime
policy settings. No production writes or FTW requests occurred. Candidate counts
are subject to fresh authorization, target, editability and payload prerequisites.
Skipped broker rows are explicitly reported, not described as successfully saved.

Searchable HTML and CSV artifacts are under the local output directory
`C:/Users/Hp/Erisapros_dashboard/outputs/global-policy-2026-12-07/replay/`.
Private snapshots and customer reports are not committed to the repository.

## Approved releases and live regression evidence

The user confirmed human review and pre-release manual QA for PR #194 and
approved release. The user also explicitly authorized subsequent in-scope
fixes, PR merges, deployment and retesting without waiting for further routine
approval. Browser access was restored and the frozen live validation completed.

| PR | Change | Evidence |
| --- | --- | --- |
| #194 | Shared source priority, ordinary decisions, broker merge and ownership | Released; ordinary and broker sends have actual FTW readback. |
| #195 | Verified partial update labels | Live browser confirms verified writes remain distinct from complete filing status. |
| #196 | Compatible persisted source-group bindings | Unchanged originals pass; source/reviewer changes remain protected. |
| #197 | Read-only recovery after a gateway timeout | Live recovery observed: a new verified receipt clears the timeout without another send. |
| #198 | Validate intended automatic broker merges | Live broker address-reflow case completed; five scalar fields and broker update verified. |
| #199 | Separate benefit destination ownership | Live query no longer assigns a Life view to a disability sibling; the child's own verified destination survives refresh. |
| #200 | Accurate readiness wording | Live destination/coupled-conflict cases say action is needed instead of claiming ready to send. |
| #201 | Preserve visible credit for reconciled partial receipts | Live reload retains 14 verified results while the filing remains incomplete. |
| #202 | Printed policy boundaries and related suffix lists | Live on both services; exact image passed 3,676 tests, 16 skipped. Universal Waste STD retried through normal refresh and all 17 fields were verified. Bedgear's related suffixes now require a destination choice instead of repeating rejected creation. |
| #204 | Optional addresses in automatic broker merges | Live on both services; exact image passed 3,686 tests, 16 skipped. Automatic preflight, XML construction and preservation verification accept usable recipients with optional address gaps. Live MLS, Marathon and Villa preflight no longer rejects these rows solely for partial addresses; independent conflicts, ambiguous identity and destination prerequisites remain. Actual writer/readback paths are covered by integration tests. |

The #198/#199 production image passed 3,657 tests with 16 skips. Each frontend
follow-up passed the review UI suite, TypeScript/Vite production build and
built-app smoke test. Source-format regressions cover original-reading
preservation, manual and completed states, confirmed targets, unknown outcomes,
verified rollback and real prepare/send/readback with repeat-query behavior.

## Final first-50 live validation

The frozen scope remains 50 client keys and 321 views; it has not been replaced
with a smaller set of passing cases. Browser observations cover all 321 views
across all 50 clients. All 87 historically completed filing views and all five
grouping overviews were visited read-only. Unfinished eligible filings are
refreshed through the normal UI; conflicts, unknown destinations, invalid formats,
account restrictions and Bring Forward requirements are not bypassed.

The final read-only snapshot captured all 321 reviews and 17,485 fields.
Comparison with the pre-send snapshot found no changes to 4,952 fields or saved
receipts on the 90 historically completed records (87 filing views plus three
completed grouping overviews). All 11 explicit scalar reviewer choices remained
unchanged. The final source-preservation audit found no changed source pointers
or package references across all 321 views. There were no new dispatches to
historical records.

Successful full and partial writes have literal vendor readback. A failed
replacement's original inventory was automatically restored and verified before
diagnosis; an unknown send is queried before retrying. The final report
distinguishes verified writes, genuine current-value conflicts, technical
prerequisites, skipped broker rows and unavailable cases. Searchable HTML and CSV
reports are complete. No initiated requests remained outstanding at the snapshot.

The final snapshot window was 03:13:37–03:17:17 UTC on December 8. SHA-256:

`a7bcd39e557f184db0a1390092524b104555b0bd57e1861bf2b9bb663bda4469`

| Final audit | Result |
| --- | --- |
| Initially unfinished filing views evaluated | 229 |
| Additional completed views | 52 |
| Automation outcomes | 52 completed; 163 action needed; 11 account-disabled; two Bring Forward required; one failed |
| Eligible ready views waiting unsent | Zero |
| Formatting/empty false conflicts | Zero |
| Classification-zero matching-source false conflicts | Zero |
| Eligible decision-count mismatches | Zero |
| New dispatch evidence | 108 views: 106 successful full readbacks; two failed/rejected attempts with verified restoration |
| Literal readback documents | 564 Schedule A documents and 22 Form 5500 documents |
| Preservation readback | 969 broker rows and 465 nonselected documents; zero mismatches or uncheckable results |

Write auditing uses immutable dispatch-intent XML and literal vendor observations,
not regenerated review previews. Partial verified writes can still have real
conflicts. Four legacy decision-count differences on account-restricted records
are reported separately; those records were not reprocessed or granted access.
Potential update fields held by prerequisites are not described as eligible
unsent work. Two prior failed/rejected attempts had verified restoration and
were not treated as unknown successes or blindly retried.

Private customer observations, response/readback data, snapshots and the interim
report are retained under the local output directory
`C:/Users/Hp/Erisapros_dashboard/outputs/global-policy-2026-12-08-release/`.
They are not committed to the repository or published to Slack/Sheets.

## Production versions

### Shortened-value receipt regression found during live testing

An ordinary carrier name longer than FT Williams' 70-character limit was
correctly shortened by the outgoing contract and the whole payload passed actual
vendor readback. The per-field outcome still compared the original source text,
leaving 16 of 17 fields credited and creating a false conflict on refresh.

The correction records the actual serialized field value separately from the
original source value. A successful literal readback can acknowledge the allowed
shortened representation only for the same source, field, plan/year and target.
Later source edits, changed current values, missing proof and different targets
retain ordinary conflict behavior. Legacy false failures require their saved
literal proof and query identity; no additional vendor send is used for recovery.

The send/refresh regression failed before the fix. Eight new integration checks
cover carrier and Form 5500 sponsor names, legacy recovery, changed current/source
values, missing proof, another plan's evidence and compound-address receipts.
The final focused checks passed 82 tests and 26 subtests. Before the additional
compound-address guard, the full local backend suite passed 3,706 tests and 330 subtests,
with three skipped and one SDK deprecation warning. The exact production-image
build passed 3,694 tests with 16 skipped. PR #206 is live. Both affected live
examples now credit all 17 fields, show every workflow step complete and require
no further update. A legacy activity detail retains its earlier label, but it no
longer creates a review or sending gate.

### Classification zeros over extracted amounts

The final browser checks found a shared selection error: a rating classification
replaced an extracted nonzero amount with a zero proposal. One example's reported
premium already matched the current whole-dollar FT Williams amount, yet the
machine zero generated a conflict. It was not a reviewer choice.

The correction keeps the original reported amount and provenance during new
classification, repairs recognizable legacy classification-zero proposals during
comparison and dispatch, and uses the same rating applicability filter for the
comparison as for the outbound XML. An inapplicable section remains excluded;
classification and destination prerequisites are not waived. Explicit zeros,
reviewer choices and independently calculated totals retain their own behavior.

A read-only scan covered all 17,485 fields in the frozen 321 views. It found this
stored pattern in 20 views: 19 initially unfinished views require release retests,
and one historically completed view will remain untouched. These are affected
proposals, not a claim that all 20 currently have false conflicts. The full local
suite passed 3,727 tests and 330 subtests, with three skipped, one SDK warning and
two failures in migration expectations that required the old zero replacement.
After correcting those expectations, all 165 focused tests and three subtests
passed. The exact merged-image Linux build passed 3,716 tests, with 16 skipped and
one SDK warning; frontend checks also passed. PR #207 is live and stable.
All 19 initially unfinished affected views were retested: 16 normal refreshes
plus three read-only completed-view audits. One additional previously unobserved
view was refreshed (20 distinct views and 17 refreshes in total).
The historically completed example remained
untouched. The three false premium conflicts cleared. One STD filing completed
automatically with 15 verified fields and a verified broker update. All 321 views
across the frozen first 50 clients have now been observed in the browser; no
initiated requests remain outstanding. Final preservation audits and the report
are complete, as recorded above.

### Form 5500 line 11 is distinct from Schedule A Question 11

The completion audit found that the deferred Question 11 exception matched every
rule containing `11_`, including the Form 5500 beginning-participant count.
Four local regression checks failed: blank current, matching current, conflicting
current and the published-field policy matrix. A selected count of 128 against
current 128 incorrectly returned BLOCKED for an extraction warning.

Limit the exception to Schedule A rule keys. Form 5500 participant counts use the
ordinary selection policy; an unreadable blank preserves current without a write.
The actual Schedule A Question 11 policy, payload formats and reviewer ownership
remain unchanged. All 120 focused checks pass, including the real service
prepare/send/readback/refresh boundary and every published field key.

A read-only replay inspected all 17,485 original fields. The only affected stored
comparison is on a retained grouping overview, which is not an active sending
view and will not be reprocessed. No active filing in the frozen scope currently
has this hold. PR #208 is live. The exact merged Linux image passed 3,724 tests
with 16 skips and one existing SDK warning. All 169 locked dependencies and
production frontend/review/broker UI checks passed. All four final live controls
passed: matching participants skip, different current participants conflict,
usable participants against blank current become Will Update, and actual
Schedule A Question 11 remains unchanged. No held Bring Forward action was taken.

The production release branch is `codex/automated-ftw-workflow`.
The last verified stable backend is commit
`f9a47a14d7a76dc821a4774c5bf2d59941d69a79`, API task definition 263 and worker 252,
using image digest
`sha256:ecf1c7035a53d7eab38f2e37092b307ce47ef35a79deb76cf8e6f301d97e1bb9`.
Both services were stable with one running task each, no pending tasks, health
HTTP 200 and no new-task error logs, checked at 03:19:00 UTC on December 8.
The optional-address release retains the earlier verified source-format behavior.
Its live preflight retests confirm address gaps alone no longer skip usable broker
rows. These particular retests still have independent prerequisites, so they are
not evidence that their held broker writes were sent. Browser coverage of all
50 clients is complete; separate prerequisites have not been waived.

CodeBuild `erisapros-production-backend:34f71a48-5a82-4240-a370-33be57073341`
succeeded on the exact merged source. The immediate rollback remains PR #207,
API 262 / worker 251, image
`sha256:109fee8bd4fee4b6cb6be493f639f8caeec1e8bb59789ad9e5d1296e49e8f2ad`.

The live frontend is commit `08eed47951aa7aea866e9a461cab2444f4dd9698`, asset
`assets/index-dbpDkLVs.js`. Public CDN HTML/JS/CSS hashes match the tested build
and the invalidation is complete, checked at 03:18:59 UTC. The index SHA-256 is
`f802d1bc46440794fae3d5e8b9ddc30ee189886db991a1b8039ade2218fa51e4`.

Each release retained exact prior task definitions and versioned frontend index
rollback evidence. Only application images/assets changed; automation settings,
account authorization, infrastructure configuration and queued work were retained.

The original-source audit read 617 unique stored documents: 554 have native text
and 63 require OCR or visual inspection. All 654 available stored-hash checks
passed, including the original/view bindings of all 17 nested schedules. Four
worksheet-only intake packages are waiting for Schedule A and are not stored
document parsing failures. The initial harness's five read errors were these
metadata-only reference keys; the retained evidence distinguishes them from
actual parser failures (zero among stored documents).

The historical layout replay manifest is absent from both checkouts. Readability,
hash consistency and backend fixture checks do not establish semantic accuracy
or substitute for semantic validation. All stored views were browser-observed;
the four metadata-only packages could not undergo source-to-vendor testing until
their Schedule A documents exist. No missing source or destination was invented.

## Final deliverables

The private release output contains `reports/after/report.html` and
`reports/after/filings.csv`. The CSV has 321 unique view rows, 22 columns and a
UTF-8 BOM; its spreadsheet export passed round-trip and visual checks.
`content-verification.json` records scope, deployment version, hashes and a
credential-redaction check with zero remaining exposures. Original private
evidence is retained unchanged; customer reports are not committed or published
to Slack/Sheets.

The final report's rendered controls passed: 321 views initially, one for a
specific search, zero unobserved views, 321 observed views, and four missing-source
prerequisite views. Expanded details displayed 51 fields for the selected view;
the CSV link targets the accompanying `filings.csv`. Results are recorded in
`reports/after/browser-verification.json`.

Completion covers the agreed shared policy, release, frozen browser coverage,
preservation audits and reports. Genuine conflicts, invalid formats, uncertain
targets, missing documents and existing authorization limits remain separate
outcomes. Documentation-only updates require no application deployment.
